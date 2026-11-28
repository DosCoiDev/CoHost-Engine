from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch,MagicMock
import io,json,tempfile
from tools import chat_connection_probe as probe
from youtube_chat import configuration


class ProbeWaitTests(TestCase):
    def test_short_poll_interval_still_allows_time_to_type(self):
        self.assertEqual(probe.next_delay({'pollingIntervalMillis':5000},configuration({})),30)

    def test_server_interval_is_never_shortened(self):
        self.assertEqual(probe.next_delay({'pollingIntervalMillis':45000},configuration({})),45)

    def test_three_polls_wait_thirty_seconds_each_without_extra_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'logs').mkdir();(root/'config.json').write_text('{}','utf-8')
            source=MagicMock(units=16);source.resolve.return_value='chat'
            source.poll.return_value={'items':[],'pollingIntervalMillis':5000,'nextPageToken':'cursor'}
            output=io.StringIO()
            with patch.object(probe,'ROOT',root),patch.object(probe,'YouTubeTransport',return_value=source),patch.object(probe.time,'sleep') as sleep,redirect_stdout(output):
                self.assertEqual(probe.run_probe('SAMPLEvid01'),0)
            self.assertEqual(source.resolve.call_count,1);self.assertEqual(source.poll.call_count,3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[30,30])
            self.assertIn('約60秒',output.getvalue());self.assertIn('今回の待機中に新着',output.getvalue())
            report=json.loads(next((root/'logs').glob('*_result.json')).read_text('utf-8'))
            self.assertEqual(report['list_calls'],3);self.assertEqual(report['llm_requests'],0)
