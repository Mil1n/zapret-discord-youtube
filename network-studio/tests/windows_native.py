"""Native Windows read-only smoke used by CI. Only ICMP loopback; no external calls."""
import sys
import pathlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from network_studio.inventory import snapshot
from network_studio.latency import monitor_latency,summarize

def main():
    if sys.platform!='win32':
        print('Windows-only smoke skipped')
        return
    result=snapshot()
    assert result['platform']=='Windows'
    assert isinstance(result['processes'],list) and result['processes'],result['errors']
    assert all(set(p)=={'name','pid'} for p in result['processes'])
    assert all(isinstance(result[key],list) for key in ('services','drivers','adapters'))
    # Read-only category failure is not counted as an empty successful list.
    print('Windows inventory returned categories, errors:',result['errors'])
    samples=monitor_latency('127.0.0.1',count=1,timeout=1,interval=.25)
    summary=summarize(samples)
    assert summary.sent==1,summary
    assert summary.received==1 or summary.errors==1 or summary.unreachable==1 or summary.timeouts==1
    print('Native loopback:', samples[0].status, '; no external destination')
    assert summary.received==1, 'Expected ICMP loopback reply'

if __name__=='__main__':main()
