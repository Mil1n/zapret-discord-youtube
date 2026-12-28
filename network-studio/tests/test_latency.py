import ctypes
import math
import subprocess
import threading
import unittest
from unittest.mock import patch

from network_studio import latency as net


class Latency(unittest.TestCase):
    def test_explicit_literal_only_and_numeric_bounds(self):
        for target in ("127.0.0.1", " 192.0.2.1 ", "10.0.0.1"):
            self.assertEqual(net.validate_target(target), target.strip())
        for target in ("localhost", "https://example.test", "1.2.3.4;echo", "1.2.3.4/24", "1.2.3.4 5.6.7.8", "::1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "--help", None):
            with self.subTest(target=target), self.assertRaises(ValueError):
                net.validate_target(target)
        net.validate_settings(20, 0.25, 3)
        for settings in [(0,1,1),(21,1,1),(True,1,1),(1,0,1),(1,6,1),(1,1,0),(1,1,4),(1,math.nan,1)]:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                net.validate_settings(*settings)

    def test_windows_statuses_never_confuse_error_and_loss_or_zero(self):
        self.assertEqual(net.classify_windows_reply(1,0,0),net.Sample(1,"ok",0.0,"Ответ ICMP."))
        self.assertEqual(net.classify_windows_reply(1,0,7).latency_ms,7)
        self.assertEqual(net.classify_windows_reply(2,11010).status,"timeout")
        self.assertEqual(net.classify_windows_reply(3,11003).status,"unreachable")
        self.assertEqual(net.classify_windows_reply(4,11050).status,"error")
        self.assertEqual(net.classify_windows_reply(4,11018).status,"error")
        self.assertEqual(net.classify_windows_reply(5,0).status,"error")

    def test_windows_api_fixed_request_and_reply_buffer_mock(self):
        class Fn:
            def __init__(self, func): self.func=func
            def __call__(self,*args): return self.func(*args)
        closed=[]
        sent=[]
        class Api:
            IcmpCreateFile=Fn(lambda: 42)
            IcmpCloseHandle=Fn(lambda handle: closed.append(handle) or 1)
        api=Api()
        def send(handle,address,payload,size,options,reply,reply_size,timeout):
            sent.append((handle,address,size,options,reply_size,timeout))
            buffer=ctypes.cast(reply,ctypes.POINTER(ctypes.c_uint32))
            buffer[0]=address;buffer[1]=0;buffer[2]=12
            return 1
        api.IcmpSendEcho=Fn(send)
        with patch.object(ctypes,"WinDLL",return_value=api,create=True),patch.object(ctypes,"set_last_error",return_value=None,create=True):
            result=net._windows_probe("127.0.0.1",1,.5)
        self.assertEqual(result.status,"ok");self.assertEqual(result.latency_ms,12)
        self.assertEqual(closed,[42]);self.assertEqual(sent[0][3],None);self.assertEqual(sent[0][-1],500)
        api.IcmpSendEcho=Fn(lambda *_:0)
        with patch.object(ctypes,"WinDLL",return_value=api,create=True),patch.object(ctypes,"set_last_error",return_value=None,create=True),patch.object(ctypes,"get_last_error",return_value=11010,create=True):
            self.assertEqual(net._windows_probe("127.0.0.1",1,1).status,"timeout")
        self.assertEqual(closed,[42,42])

    def test_linux_parse_reply_timeout_unreachable_error(self):
        stdout="64 bytes from 127.0.0.1: icmp_seq=1 ttl=64 time=0.034 ms\n1 packets transmitted, 1 received"
        self.assertEqual(net.classify_linux_result(1,0,stdout).latency_ms,.034)
        bound=net.classify_linux_result(1,0,stdout.replace("=0.034","<1"))
        self.assertEqual(bound.latency_ms,1)
        self.assertEqual(net.classify_linux_result(2,1,"1 packets transmitted, 0 received, 100% packet loss").status,"timeout")
        self.assertEqual(net.classify_linux_result(3,1,"From 192.0.2.254 icmp_seq=1 Destination Host Unreachable").status,"unreachable")
        self.assertEqual(net.classify_linux_result(4,2,"","ping: connect: Network is unreachable").status,"error")
        self.assertEqual(net.classify_linux_result(5,1,"1 packets transmitted, 0 received","ping: local error").status,"error")
        self.assertEqual(net.classify_linux_result(6,0,"rtt min/avg/max/mdev = 1/2/3/4 ms").status,"error")
        self.assertEqual(net.classify_linux_result(7,1,"unexpected output").status,"error")

    def test_linux_fixed_argv_no_shell_and_local_failures(self):
        fake=subprocess.CompletedProcess([],0,"64 bytes from 127.0.0.1: icmp_seq=1 ttl=64 time=1.2 ms","")
        with patch.object(net.subprocess,"run",return_value=fake) as run:
            self.assertEqual(net._linux_probe("127.0.0.1",1,.5).latency_ms,1.2)
            args,kw=run.call_args
            self.assertEqual(args[0],["ping","-4","-n","-c","1","-W","0.5","--","127.0.0.1"])
            self.assertFalse(kw["shell"]);self.assertEqual(kw["env"]["LC_ALL"],"C")
        for err in (FileNotFoundError(),PermissionError(),subprocess.TimeoutExpired("ping",1)):
            with patch.object(net.subprocess,"run",side_effect=err):
                self.assertEqual(net._linux_probe("127.0.0.1",1,1).status,"error")

    def test_summary_known_failures_vs_execution_errors(self):
        samples=[net.Sample(1,"ok",0),net.Sample(2,"timeout"),net.Sample(3,"error"),net.Sample(4,"ok",10),net.Sample(5,"unreachable"),net.Sample(6,"ok",20)]
        s=net.summarize(samples)
        self.assertEqual((s.sent,s.received,s.timeouts,s.unreachable,s.errors),(6,3,1,1,1))
        self.assertEqual(s.loss_percent,40)
        self.assertEqual((s.avg_ms,s.min_ms,s.max_ms,s.jitter_ms),(10,0,20,10))
        empty=net.summarize([net.Sample(1,"error")])
        self.assertIsNone(empty.loss_percent);self.assertIsNone(empty.avg_ms);self.assertIsNone(empty.jitter_ms)
        one=net.summarize([net.Sample(1,"ok",4)])
        self.assertEqual(one.loss_percent,0);self.assertIsNone(one.jitter_ms)

    def test_monitor_bounded_stop_before_series_and_callback(self):
        stopped=threading.Event();stopped.set()
        with patch.object(net,"probe_once") as probe:
            self.assertEqual(net.monitor_latency(stop_event=stopped),[]);probe.assert_not_called()
        stopped.clear();emitted=[]
        def sample(target,index,timeout):
            self.assertEqual(target,"127.0.0.1")
            return net.Sample(index,"ok",1.)
        def callback(record):
            emitted.append(record);stopped.set()
        with patch.object(net,"probe_once",side_effect=sample) as probe:
            result=net.monitor_latency(count=20,interval=.25,stop_event=stopped,on_sample=callback)
            self.assertEqual(len(result),1);self.assertEqual(result,emitted);probe.assert_called_once()

    def test_monitor_stops_local_errors_and_exact_count_without_extra_probe(self):
        with patch.object(net,"probe_once",return_value=net.Sample(1,"error")) as probe:
            self.assertEqual(len(net.monitor_latency(count=20)),1);probe.assert_called_once()
        class Immediate:
            # Synthetic deterministic event; no sleeps in unit tests.
            def is_set(self): return False
            def wait(self,_): return False
        with patch.object(net,"probe_once",side_effect=lambda target,index,timeout:net.Sample(index,"timeout")) as probe:
            result=net.monitor_latency(count=3,interval=.25,stop_event=Immediate())
            self.assertEqual([x.index for x in result],[1,2,3]);self.assertEqual(probe.call_count,3)


if __name__=="__main__":
    unittest.main()
