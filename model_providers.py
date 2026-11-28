"""Small per-speaker adapter. Prompts, generation gates and audio stay external."""
from concurrent.futures import CancelledError
from datetime import datetime
from pathlib import Path
import json
import math
import os
import queue
import re
import ssl
import threading
import time
import uuid


class ProviderConfigurationError(ValueError):
    pass


class ProviderRequestError(RuntimeError):
    pass


def redact(value):
    value = str(value)
    for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY'):
        secret = os.environ.get(name)
        if secret:
            value = value.replace(secret, '[API key redacted]')
    return re.sub(r'sk-[A-Za-z0-9_.*-]+', '[API key redacted]', value)


def plans_from_config(config, model_override=None):
    """The legacy root model remains the summary/rollback model."""
    default = dict(provider='openai', model=model_override or config['model'],
                   max_tokens=config['max_output_tokens'],
                   reasoning_effort=(config.get('reasoning_effort') if not model_override or model_override==config['model'] else None),
                   timeout_seconds=35.0, sdk_max_retries=1)
    raw = config.get('speaker_models', {})
    if not isinstance(raw, dict) or type(raw.get('enabled', False)) is not bool:
        raise ProviderConfigurationError('speaker_models.enabled must be boolean')
    enabled = raw.get('enabled', False) and not model_override
    result = {}
    for speaker in ('host_a', 'host_b'):
        override = raw.get(speaker, {}) if enabled else {}
        if not isinstance(override, dict):
            raise ProviderConfigurationError('speaker_models.'+speaker+' must be an object')
        item = default | override
        if item['provider']=='anthropic':
            modern=item['model'].startswith('claude-sonnet-5-5')
            item.setdefault('thinking', {'type':'between_tools'} if modern else None)
            item.setdefault('output_config', {'effort':'low'} if modern else None)
            if 'timeout_seconds' not in override:item['timeout_seconds']=8.0
            if 'sdk_max_retries' not in override:item['sdk_max_retries']=0
        validate_plan(item)
        fallback = item.get('fallback')
        if fallback is not None:
            if item['provider']!='anthropic' or not isinstance(fallback, dict):
                raise ProviderConfigurationError('Fallback is only supported for an Anthropic primary')
            item['fallback'] = default | fallback
            validate_plan(item['fallback'])
            if item['fallback']['provider']!='openai':
                raise ProviderConfigurationError('Fallback must use OpenAI')
        result[speaker] = item
    return result


def validate_plan(item):
    if item.get('provider') not in ('openai','anthropic'):
        raise ProviderConfigurationError('provider must be openai or anthropic')
    if not isinstance(item.get('model'), str) or not item['model'].strip():
        raise ProviderConfigurationError('model must be nonempty')
    if type(item.get('max_tokens')) is not int or not 1<=item['max_tokens']<=10000:
        raise ProviderConfigurationError('max_tokens must be 1..10000')
    timeout = item.get('timeout_seconds')
    if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not math.isfinite(timeout) or not .1<=timeout<=120:
        raise ProviderConfigurationError('timeout_seconds must be 0.1..120')
    if type(item.get('sdk_max_retries')) is not int or not 0<=item['sdk_max_retries']<=2:
        raise ProviderConfigurationError('sdk_max_retries must be 0..2')
    if any(k in item for k in ('api_key','temperature','top_p','top_k')):
        raise ProviderConfigurationError('Do not put API keys or sampling parameters in speaker_models')
    if item['provider']=='anthropic':
        thinking=item.get('thinking')
        if thinking is not None and (not isinstance(thinking,dict) or thinking.get('type') not in ('between_tools','enabled','disabled','adaptive')):
            raise ProviderConfigurationError('Invalid Anthropic thinking configuration')
        if item['model'].startswith('claude-sonnet-5-5') and thinking!={'type':'between_tools'}:
            raise ProviderConfigurationError('This model requires between_tools thinking')
        if item.get('output_config') is not None and item['output_config'] not in ({'effort':'low'},{'effort':'medium'},{'effort':'high'}):
            raise ProviderConfigurationError('Unsupported effort; use low/medium/high or omit')


def required_keys(plans):
    # Existing session summaries still use OpenAI even with both speakers Claude.
    names = {'OPENAI_API_KEY'}
    if any(p['provider']=='anthropic' for p in plans.values()):
        names.add('ANTHROPIC_API_KEY')
    return sorted(name for name in names if not os.environ.get(name))


def anthropic_messages(messages):
    """Keep the director's exact strings, including labeled dialogue/Observation.

    The existing director uses one system + one labeled-context user message;
    this adapter does not reinterpret HostB as Claude's previous assistant turn.
    """
    system = []
    turns = []
    for message in messages:
        role, content = message['role'], message['content']
        if role=='system':
            system.append(content)
        elif role in ('user','assistant'):
            turns.append({'role':role,'content':content})
        else:
            raise ProviderConfigurationError('Unsupported conversation role')
    if not turns:
        raise ProviderConfigurationError('Messages API needs a user/assistant message')
    return '\n\n'.join(system), turns


def value(obj, key, default=None):
    return obj.get(key,default) if isinstance(obj,dict) else getattr(obj,key,default)


def usage_values(usage):
    # Preserve native cache counters separately; no price/billing inference.
    if hasattr(usage,'model_dump'):
        usage=usage.model_dump()
    if not isinstance(usage,dict):return {}
    return {k:v for k,v in usage.items() if type(v) is int and v>=0 and k in
            ('input_tokens','output_tokens','prompt_tokens','completion_tokens','total_tokens',
             'cache_read_input_tokens','cache_creation_input_tokens')}


class ProviderMetrics:
    """Bounded async audit, no request bodies, response text, credentials or prices."""
    def __init__(self, path):
        self.path=Path(path);self.queue=queue.Queue(maxsize=2048)
        self.stop=threading.Event();self.errors=0;self.dropped=0
        self.worker=threading.Thread(target=self._work,name='provider-metrics',daemon=True)
        self.worker.start()

    def record(self,event,**fields):
        item=dict(event=event,time=datetime.now().astimezone().isoformat(timespec='milliseconds'),
                  monotonic=time.monotonic(),**fields)
        try:self.queue.put_nowait(item)
        except queue.Full:self.dropped+=1

    def _work(self):
        while not self.stop.is_set() or not self.queue.empty():
            try:item=self.queue.get(timeout=.05)
            except queue.Empty:continue
            try:
                self.path.parent.mkdir(parents=True,exist_ok=True)
                with self.path.open('a',encoding='utf-8') as f:
                    f.write(json.dumps(item,ensure_ascii=False)+'\n')
            except Exception:self.errors+=1
            finally:self.queue.task_done()

    def close(self):
        self.stop.set();self.worker.join(timeout=2)


class PlaybackObserver:
    """Fan out the existing real-audio hooks; never drive audio or avatars."""
    def __init__(self,subtitles,metrics):
        self.subtitles=subtitles;self.metrics=metrics;self.active={}
        self.last_end=None;self.last_log_id=None;self.lock=threading.Lock()

    def start(self,uid,speaker,text,expected_seconds=None,log_utterance_id=None):
        from subtitles import safe_call
        now=time.monotonic();log_id=log_utterance_id or uid
        with self.lock:
            gap=None if self.last_end is None else max(0,now-self.last_end)
            turn_change=log_id!=self.last_log_id
            self.active[uid]=(speaker,log_id)
        self.metrics.record('audio_start',speaker=speaker,utterance_id=uid,
            log_utterance_id=log_id,gap_seconds=gap,turn_change=turn_change)
        safe_call(self.subtitles,'start',uid,speaker,text,expected_seconds=expected_seconds,
                  log_utterance_id=log_id)

    def end(self,uid,interrupted=False,played_seconds=None):
        from subtitles import safe_call
        now=time.monotonic()
        with self.lock:
            speaker,log_id=self.active.pop(uid,(None,None))
            self.last_end=now;self.last_log_id=log_id
        self.metrics.record('audio_end',speaker=speaker,utterance_id=uid,
            interrupted=bool(interrupted),played_seconds=played_seconds)
        safe_call(self.subtitles,'end',uid,interrupted=interrupted,played_seconds=played_seconds)


class SpeakerRouter:
    def __init__(self,plans,openai_client,metrics,*,anthropic_client=None):
        self.plans=plans;self.openai=openai_client;self.metrics=metrics
        self.anthropic=anthropic_client;self.owned_anthropic=False
        self.lock=threading.Lock();self.generation_current=lambda:True
        self.local=threading.local()
        self.active_requests=0;self.closing=False

    def _check(self):
        if self.closing or not self.generation_current():raise CancelledError('Stale generation or session closing')

    def _anthropic(self):
        with self.lock:
            if self.anthropic is None:
                try:from anthropic import Anthropic,DefaultHttpxClient
                except ImportError:
                    raise ProviderConfigurationError('Anthropic SDK missing: python -m pip install -r requirements.txt') from None
                self.anthropic=Anthropic(api_key=os.environ.get('ANTHROPIC_API_KEY'),max_retries=0,
                    http_client=DefaultHttpxClient(verify=ssl.create_default_context()))
                self.owned_anthropic=True
            return self.anthropic

    def _request(self,speaker,plan,messages,*,fallback=False):
        self._check()
        provider=plan['provider'];started=time.monotonic();request_id=uuid.uuid4().hex
        self.metrics.record('request_start',request_id=request_id,speaker=speaker,provider=provider,
            model=plan['model'],fallback=fallback,sdk_max_retries=plan['sdk_max_retries'],streaming=False)
        response=None
        try:
            if provider=='anthropic':
                system,turns=anthropic_messages(messages)
                options={k:plan[k] for k in ('thinking','output_config') if plan.get(k) is not None}
                response=self._anthropic().with_options(timeout=plan['timeout_seconds'],max_retries=plan['sdk_max_retries']).messages.create(
                    model=plan['model'],system=system,messages=turns,max_tokens=plan['max_tokens'],
                    **options)
                text=''.join(value(block,'text','') for block in value(response,'content',[])
                             if value(block,'type')=='text')
                stop_reason=value(response,'stop_reason')
            else:
                options=dict(max_completion_tokens=plan['max_tokens'])
                if plan.get('reasoning_effort') is not None:options['reasoning_effort']=plan['reasoning_effort']
                response=self.openai.with_options(timeout=plan['timeout_seconds'],max_retries=plan['sdk_max_retries']).chat.completions.create(
                    model=plan['model'],messages=messages,**options)
                text=response.choices[0].message.content or ''
                stop_reason=value(response.choices[0],'finish_reason')
            if not text.strip():raise ProviderRequestError('Model returned no spoken text')
        except Exception as error:
            status=getattr(error,'status_code',None)
            self.metrics.record('request_error',request_id=request_id,speaker=speaker,provider=provider,
                model=plan['model'],fallback=fallback,elapsed_seconds=time.monotonic()-started,
                error_type=type(error).__name__,status_code=status,
                usage=usage_values(value(response,'usage')),ttft_seconds=None)
            raise
        self.metrics.record('request_result',request_id=request_id,speaker=speaker,provider=provider,
            model=plan['model'],fallback=fallback,elapsed_seconds=time.monotonic()-started,
            ttft_seconds=None,streaming=False,usage=usage_values(value(response,'usage')),
            stop_reason=stop_reason,truncated=stop_reason in ('max_tokens','length'))
        self.local.last_result=dict(provider=provider,model=plan['model'],fallback=fallback)
        if stop_reason in ('max_tokens','length'):
            print(f'[出力上限到達: {speaker}/{provider} max_tokens={plan["max_tokens"]}。設定調整を検討]',flush=True)
        self._check()  # Late results are accounted for, but never sent to TTS.
        return text

    @staticmethod
    def transient(error):
        # Authentication/400/404/422 and local configuration failures are explicit.
        status=getattr(error,'status_code',None)
        if isinstance(status,int):return status in (408,429) or 500<=status<=599
        try:
            import anthropic
            return isinstance(error,(anthropic.APITimeoutError,anthropic.APIConnectionError))
        except ImportError:return False

    def _complete(self,speaker,messages):
        plan=self.plans[speaker]
        try:return self._request(speaker,plan,messages)
        except CancelledError:raise
        except Exception as error:
            self._check()  # Never spend a fallback on an invalidated prefetch.
            fallback=plan.get('fallback')
            status=getattr(error,'status_code',None)
            if plan['provider']=='anthropic' and fallback is not None and self.transient(error):
                self.metrics.record('fallback',speaker=speaker,from_provider='anthropic',from_model=plan['model'],
                    to_provider='openai',to_model=fallback['model'],error_type=type(error).__name__,status_code=status)
                print(f'[Claude一時障害: {type(error).__name__}/{status} → {speaker}のみ{fallback["model"]}]',flush=True)
                try:return self._request(speaker,fallback,messages,fallback=True)
                except CancelledError:raise
                except Exception as fallback_error:
                    raise ProviderRequestError(f'Fallback failed: {type(fallback_error).__name__} / HTTP {getattr(fallback_error,"status_code",None)}') from None
            if isinstance(error,ProviderConfigurationError):raise
            raise ProviderRequestError(f'{speaker}/{plan["provider"]} failed: {type(error).__name__} / HTTP {status}; credentials/model/parameters must be checked for 4xx') from None

    def complete(self,speaker,messages):
        with self.lock:
            if self.closing:raise CancelledError('Provider session is closing')
            self.active_requests+=1
        try:return self._complete(speaker,messages)
        finally:
            with self.lock:
                self.active_requests-=1
                finish=self.closing and self.active_requests==0
            if finish:self._finish_close()

    def summary(self,messages,model,reasoning_effort):
        # Keep the existing OpenAI summary model, 650-token cap and retry budget.
        return self._request('summary',dict(provider='openai',model=model,max_tokens=650,
            reasoning_effort=reasoning_effort,timeout_seconds=35.0,sdk_max_retries=1),messages)

    def _finish_close(self):
        if self.owned_anthropic:
            try:self.anthropic.close()
            except Exception:pass
        self.metrics.close()

    def close(self):
        # Existing generation workers may still be finishing discarded jobs.
        # Never close their HTTP transport underneath an active request.
        with self.lock:
            if self.closing:return
            self.closing=True
            active=self.active_requests
        self.metrics.record('session_end',active_requests=active)
        if active==0:self._finish_close()
