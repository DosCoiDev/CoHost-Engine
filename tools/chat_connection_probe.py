"""Bounded live YouTube check: 1 resolve + at most 3 list calls, no LLM."""
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
import argparse,json,sys,time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from youtube_chat import ChatManager,configuration,video_id
from youtube_transport import YouTubeTransport,ChatAPIError

ROOT=Path(__file__).resolve().parents[1]


def next_delay(batch,config):
    # Three polls must leave enough time to switch to YouTube and type.
    # Never undercut the server-specified interval.
    return max(30.,config['poll_floor_seconds'],float(batch.get('pollingIntervalMillis',5000))/1000)


def run_probe(target,*,speak=False):
    raw=json.loads((ROOT/'config.json').read_text('utf-8'))
    cfg=configuration(raw.get('youtube_chat',{})|dict(video_id=video_id(target),transport='list',quota_budget_units=16))
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    store=SimpleNamespace(path=ROOT/'logs'/f'{stamp}_chat_probe.jsonl',content_logging=False)
    chat=ChatManager(ROOT,store,cfg);chat.requested=True;chat._activate()
    source=YouTubeTransport(cfg,chat.record);chat.transport=source
    voice=None;code=0;polls=0
    try:
        # Check credentials before audio setup; no values are printed or saved.
        source.auth()
        if speak:
            from main import Voicevox
            voice=Voicevox(raw['voicevox_url'],raw['voices']);voice.check()
        chat.live_chat_id=source.resolve(cfg['video_id']);chat.state='connected';chat.mode='list'
        print('接続できました。今からYouTubeへ新しく「こんちゃー」などを投稿してください。',flush=True)
        print('約60秒待ち、開始直後・約30秒後・約60秒後の最大3回取得します。接続前の投稿は読みません。',flush=True)
        deadline=time.monotonic()+90
        for index in range(3):
            batch=source.poll(chat.live_chat_id,chat.page_token);polls+=1
            chat._batch(batch,chat.stop_event)
            if voice is not None:
                p=chat.reserve('host_a',[])
                if p:
                    from subtitles import playback_scope
                    wav=voice.synthesize('host_a',p['read_text'])
                    if chat.valid(p):
                        chat.stage(p)
                        with playback_scope(store.playback_observer,'host_a',p['read_text'],f'probe-{index}',wav):voice.play(wav)
                    else:chat.cancel_reserved('expired_before_playback',requeue=False)
            status=chat.status()
            print(f'[取得{index+1}/3] 受信={status["counts"]["received"]}件 / 新着候補={status["counts"]["eligible"]}件 / '
                  f'実読上げ開始={status["counts"]["read"]}件 / 除外理由={json.dumps(status["exclusion_reasons"],ensure_ascii=False)}',flush=True)
            if index==2:break
            delay=next_delay(batch,cfg)
            if time.monotonic()+delay>deadline:break
            print(f'次の取得まで{delay:g}秒待ちます。この間にYouTubeへ新しいコメントを投稿してください。',flush=True)
            time.sleep(delay)
    except ChatAPIError as error:
        chat.state=error.reason;chat.last_error=error.reason;chat.counts['errors']+=1
        chat.record('chat_api_error',reason=error.reason,permanent=error.permanent)
        print('接続確認: '+error.reason,flush=True)
        if error.reason=='credentials_missing':print('同じPowerShellで YOUTUBE_API_KEY または YOUTUBE_ACCESS_TOKEN を設定してください。',flush=True)
        code=2
    except KeyboardInterrupt:code=130
    except Exception as error:
        # Never stringify upstream HTTP errors that could contain credentials.
        chat.last_error=type(error).__name__;chat.counts['errors']+=1;code=1
        print('診断処理エラー: '+type(error).__name__,flush=True)
    finally:
        report=chat.status()|dict(list_calls=polls,maximum_external_requests=4,llm_requests=0,
                                audio_requested=speak,real_audio=chat.counts['read']>0)
        if report['state']=='connected' and not report['counts']['eligible']:
            print('診断終了：接続は成功しましたが、今回の待機中に新着の有効コメントは取得できませんでした。',flush=True)
        path=store.path.with_name(store.path.stem+'_result.json')
        with path.open('x',encoding='utf-8') as f:json.dump(report,f,ensure_ascii=False,indent=2)
        print('確認記録: '+str(path),flush=True)
        source.close();chat.close()
        if voice is not None:voice.session.close()
    return code


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--youtube-video-id',required=True)
    parser.add_argument('--speak',action='store_true',help='Read accepted comments with HOST_A VOICEVOX; stop the regular radio first')
    args=parser.parse_args()
    raise SystemExit(run_probe(args.youtube_video_id,speak=args.speak))
