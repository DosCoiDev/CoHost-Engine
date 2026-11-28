"""Exercise the real scheduler with synthetic text, audio, chat, vision and search.

No microphone, captured screen, SDK request or outgoing socket is permitted.
The short PCM clips are silence, not synthesized speech.
"""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import argparse,io,json,sys,time,wave
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
from subtitles import audio_started,audio_ended
from vision import Observation,ObservationStore,PairObservations,validate_analysis

class MockVoice:
    def __init__(self,callback):self.callback=callback;self.session=SimpleNamespace(close=lambda:None)
    def check(self):pass
    def fork(self):return self
    def synthesize(self,speaker,text):
        time.sleep(.01)
        output=io.BytesIO()
        with wave.open(output,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000);wav.writeframes(b'\0\0'*1600)
        return output.getvalue()
    def play(self,wav):
        audio_started();time.sleep(.1);self.callback();audio_ended()

class MockVision:
    def __init__(self):
        self.store=ObservationStore();self.enabled=True;self.epoch=1
        now=time.monotonic();raw=validate_analysis({'scene':'menu','description':'Synthetic mock menu; no screen was captured.'},'Sample Game')
        self.store.publish(Observation(1,now,'2026-01-01T00:00:00+00:00',now+60,json.dumps(raw)))
        self.pairs=PairObservations(self)
    def for_turn(self,index):return self.pairs.for_turn(index)
    def stop(self):self.enabled=False

def run(turns=12):
    controls=[];searches=[];plays=[];generations=[]
    def listen(control):controls.append(control)
    def tick():
        plays.append(time.monotonic());c=controls[0]
        if len(plays)==2:c.pending.put('say ジャンプの仕組みの話をしましょう。')
        if len(plays)==4:c.chat.test()
        if len(plays)==6:c.pending.put('say サンプルゲームのジャンプを検索して')
    voice=MockVoice(tick)
    class Agent:
        client=SimpleNamespace(close=lambda:None)
        def reply(self,speaker,history,topic,observation=None):
            generations.append({'speaker':speaker,'at':time.monotonic()});time.sleep(.02)
            if speaker=='host_b' and any(h.get('viewer_comment') for h in history[-2:]):return 'コメントありがとうございます。攻略情報は未確認として考えましょう。'
            return ('ジャンプの高さが変わるだけでも、同じ道が違って見えそうです。' if speaker=='host_a'
                    else 'そうですね。まず操作のルールを一つずつ比べたいです。')
    import web_search
    original=web_search.setup_search
    def search_setup(config,store,**kw):
        manager=original(config,store,**kw)
        manager.factory=lambda *a:SimpleNamespace(run=lambda q:dict(text='これは架空のMock結果です。実際の攻略情報ではありません。',
            spoken='これは架空のMock検索結果です。実際の攻略情報ではありません。',sources=[],tool_calls=0,usage=None))
        searches.append(manager);return manager
    args=SimpleNamespace(config=None,demo=False,text_only=False,model=None,motionlab=False,turns=turns,
                         continuous=False,topic='Synthetic mock session',no_summary=True,
                         vision=False,microphone=False,youtube_chat=False,subtitles=True)
    def no_network(*a,**kw):raise AssertionError('Mock demo attempted a network connection')
    with ExitStack() as stack:
        stack.enter_context(patch('socket.socket.connect',side_effect=no_network))
        stack.enter_context(patch('socket.create_connection',side_effect=no_network))
        stack.enter_context(patch('main.OpenAIDuo',return_value=Agent()))
        stack.enter_context(patch('main.Voicevox',return_value=voice))
        stack.enter_context(patch('main.setup_vision',return_value=MockVision()))
        stack.enter_context(patch('main.Controls.start_listener',listen))
        stack.enter_context(patch('model_providers.required_keys',return_value=[]))
        stack.enter_context(patch('web_search.setup_search',side_effect=search_setup))
        # Disable live providers entirely; audio/subtitle hooks remain unchanged.
        original_config=main.read_config
        def config(*a,**kw):
            c=original_config(*a,**kw);c.pop('speaker_models',None)
            c['subtitles']={**c.get('subtitles',{}),'live_enabled':False}
            c['youtube_chat']={**c.get('youtube_chat',{}),'enabled':False}
            c['microphone']={**c.get('microphone',{}),'enabled':False}
            return c
        stack.enter_context(patch('main.read_config',side_effect=config))
        code=main.run(args)
    data=main.data_root(main.ROOT);folder=data/'validation';folder.mkdir(parents=True,exist_ok=True)
    report={'mode':'mock','real_api_requests':0,'plays':len(plays),'generations':len(generations),
            'simulated_search_requests':searches[0].counts['requests'],
            'simulated_search_reports':searches[0].counts['reported_result'],
            'audio':'local silent PCM; no actual speech or physical PTT',
            'loopback_browser_started':False}
    path=folder/'mock_demo.json';path.write_text(json.dumps(report,indent=2),'utf-8');print('Mock report:',path)
    return code

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--turns',type=int,default=12)
    args=parser.parse_args();raise SystemExit(run(args.turns))
