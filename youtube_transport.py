"""Read-only official YouTube API transport: gRPC streamList, REST list fallback.

Wire field numbers follow Google's Streaming Live Chat proto. A small compatible
descriptor ignores unneeded event types; no posting/moderation RPC exists here.
https://developers.google.com/youtube/data/live/streaming-live-chat
"""
import os
import threading
import time
from functools import lru_cache
import requests


class ChatAPIError(RuntimeError):
    def __init__(self,reason,*,permanent=False,fallback=False,retry_after=0):
        super().__init__(reason)
        self.reason=reason;self.permanent=permanent;self.fallback=fallback
        self.retry_after=retry_after


@lru_cache(maxsize=1)
def proto_classes():
    from google.protobuf import descriptor_pb2,descriptor_pool,message_factory
    f=descriptor_pb2.FileDescriptorProto(name='host_a_youtube_read.proto',package='youtube.api.v3',syntax='proto2')
    def message(name,fields):
        m=f.message_type.add(name=name)
        for name,number,kind,repeated in fields:
            field=m.field.add(name=name,number=number,label=3 if repeated else 1)
            if kind=='str':field.type=9
            elif kind=='int':field.type=5
            else:field.type=11;field.type_name='.youtube.api.v3.'+kind
    message('Request',[('live_chat_id',1,'str',False),('page_token',99,'str',False),('part',100,'str',True)])
    message('Author',[('channel_id',10101,'str',False),('display_name',103,'str',False)])
    message('Text',[('message_text',1,'str',False)])
    message('Snippet',[('type',1,'int',False),('published_at',4,'str',False),
        ('display_message',16,'str',False),('text_message_details',19,'Text',False)])
    message('Item',[('id',101,'str',False),('snippet',2,'Snippet',False),('author_details',3,'Author',False)])
    message('Response',[('next_page_token',100602,'str',False),('offline_at',2,'str',False),('items',1007,'Item',True)])
    pool=descriptor_pool.DescriptorPool();pool.Add(f)
    return tuple(message_factory.GetMessageClass(pool.FindMessageTypeByName('youtube.api.v3.'+name)) for name in ('Request','Response'))


def stream_batch(response):
    return dict(nextPageToken=response.next_page_token,offlineAt=response.offline_at,
        items=[dict(id=i.id,snippet=dict(type='textMessageEvent' if i.snippet.type==1 else 'ignored',
            publishedAt=i.snippet.published_at,textMessageDetails=dict(messageText=i.snippet.text_message_details.message_text)),
            authorDetails=dict(channelId=i.author_details.channel_id,displayName=i.author_details.display_name)) for i in response.items])


class YouTubeTransport:
    def __init__(self,config,record):
        self.config=config;self.record=record;self.session=requests.Session()
        self.lock=threading.Lock();self.call=None;self.channel=None;self.units=0

    def auth(self):
        # Credentials never go into a URL, config, exception text or log.
        key=os.environ.get('YOUTUBE_API_KEY')
        token=os.environ.get('YOUTUBE_ACCESS_TOKEN')
        if key:return {'x-goog-api-key':key}
        if token:return {'authorization':'Bearer '+token}
        raise ChatAPIError('credentials_missing',permanent=True)

    def charge(self,method,units):
        budget=self.config['quota_budget_units']
        if budget and self.units+units>budget:raise ChatAPIError('session_quota_budget',permanent=True)
        self.units+=units
        self.record('youtube_request',method=method,estimated_quota_units=self.units)

    def get(self,resource,params,cost):
        headers=self.auth();self.charge(resource+'.list',cost)
        try:
            with self.session.get('https://www.googleapis.com/youtube/v3/'+resource,
                    params=params,headers=headers,timeout=(3,self.config['timeout_seconds']),stream=True) as response:
                chunks=[];size=0
                for part in response.iter_content(16384):
                    size+=len(part)
                    if size>2*1024*1024:raise ChatAPIError('response_too_large')
                    chunks.append(part)
                import json
                try:payload=json.loads(b''.join(chunks))
                except ValueError:raise ChatAPIError('invalid_response') from None
                if response.status_code>=400:
                    errors=payload.get('error',{}).get('errors',[])
                    reason=errors[0].get('reason','') if errors else ''
                    if reason in ('invalidPageToken','pageTokenInvalid'):
                        raise ChatAPIError('cursor_invalid')
                    # Never propagate upstream messages, URLs, headers or tokens.
                    permanent=reason in ('quotaExceeded','dailyLimitExceeded','liveChatEnded','liveChatDisabled','forbidden') or response.status_code in (400,401,403,404)
                    if reason in ('rateLimitExceeded','userRateLimitExceeded'):permanent=False
                    allowed={'quotaExceeded','dailyLimitExceeded','liveChatEnded','liveChatDisabled','forbidden','rateLimitExceeded'}
                    safe=reason if reason in allowed else 'http_'+str(response.status_code)
                    try:retry=float(response.headers.get('Retry-After',0))
                    except (TypeError,ValueError):
                        try:
                            from email.utils import parsedate_to_datetime
                            retry=parsedate_to_datetime(response.headers['Retry-After']).timestamp()-time.time()
                        except Exception:retry=0
                    raise ChatAPIError(safe,permanent=permanent,retry_after=min(3600,max(0,retry)))
                return payload
        except requests.RequestException:
            raise ChatAPIError('network_or_timeout') from None

    def resolve(self,video):
        payload=self.get('videos',dict(part='liveStreamingDetails',id=video),1)
        items=payload.get('items',[])
        if not items:raise ChatAPIError('video_not_found',permanent=True)
        chat_id=items[0].get('liveStreamingDetails',{}).get('activeLiveChatId')
        if not chat_id:raise ChatAPIError('live_chat_not_active')
        return chat_id

    def poll(self,chat_id,page_token):
        params=dict(liveChatId=chat_id,part='id,snippet,authorDetails',maxResults=200)
        if page_token:params['pageToken']=page_token
        return self.get('liveChat/messages',params,5)

    def stream(self,chat_id,page_token):
        try:
            import grpc
            Request,Response=proto_classes()
        except ImportError:
            raise ChatAPIError('grpc_dependency_missing',fallback=True) from None
        credentials=self.auth();self.charge('liveChatMessages.streamList',5)
        channel=grpc.secure_channel('youtube.googleapis.com:443',grpc.ssl_channel_credentials(),
            options=[('grpc.max_receive_message_length',2*1024*1024)])
        method=channel.unary_stream('/youtube.api.v3.V3DataLiveChatMessageService/StreamList',
            request_serializer=Request.SerializeToString,response_deserializer=Response.FromString)
        request=Request(live_chat_id=chat_id,part=['id','snippet','authorDetails'])
        if page_token:request.page_token=page_token
        started=time.monotonic();received=False
        try:
            call=method(request,metadata=tuple(credentials.items()),timeout=self.config['stream_seconds'])
            with self.lock:self.call=call;self.channel=channel
            for response in call:
                received=True;yield stream_batch(response)
        except grpc.RpcError as error:
            code=error.code()
            if code==grpc.StatusCode.DEADLINE_EXCEEDED and time.monotonic()-started>=self.config['stream_seconds']-1:
                return  # Deliberate bounded connection rotation, resume token kept.
            if code==grpc.StatusCode.CANCELLED:return
            if code==grpc.StatusCode.UNIMPLEMENTED:
                raise ChatAPIError('stream_unimplemented',fallback=True) from None
            if code==grpc.StatusCode.RESOURCE_EXHAUSTED:
                detail=error.details().casefold()
                quota='quotaexceeded' in detail or 'daily' in detail or ('exceeded' in detail and 'quota' in detail)
                raise ChatAPIError('quota_exhausted' if quota else 'rate_limited',permanent=quota) from None
            if code==grpc.StatusCode.INVALID_ARGUMENT and any(word in error.details().casefold() for word in ('pagetoken','page token','page_token')):
                raise ChatAPIError('cursor_invalid') from None
            permanent=code in (grpc.StatusCode.UNAUTHENTICATED,grpc.StatusCode.PERMISSION_DENIED,grpc.StatusCode.INVALID_ARGUMENT,grpc.StatusCode.NOT_FOUND,grpc.StatusCode.FAILED_PRECONDITION)
            raise ChatAPIError('grpc_'+code.name.lower(),permanent=permanent) from None
        finally:
            with self.lock:self.call=None;self.channel=None
            channel.close()

    def cancel(self):
        with self.lock:call=self.call
        if call is not None:call.cancel()

    def close(self):
        self.cancel();self.session.close()
