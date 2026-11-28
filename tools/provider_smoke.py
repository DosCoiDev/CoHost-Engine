"""Official SDK serialization fixtures. In-memory transports, never live APIs."""
def mock_clients():
    import anthropic,httpx,httpx2,openai
    requests=[]
    def claude(request):
        import json
        body=json.loads(request.content);requests.append(('anthropic',body))
        assert not any(k in body for k in ('tools','temperature','top_p','top_k'))
        return httpx2.Response(200,json=dict(id='mock-message',type='message',role='assistant',
            model=body['model'],stop_reason='end_turn',stop_sequence=None,
            content=[dict(type='text',text='ゲームの移動ルールに注目しています。')],usage=dict(input_tokens=100,output_tokens=30)))
    def openai_reply(request):
        import json
        body=json.loads(request.content);requests.append(('openai',body))
        return httpx.Response(200,json=dict(id='mock-completion',object='chat.completion',created=0,
            model=body['model'],choices=[dict(index=0,finish_reason='stop',message=dict(role='assistant',content='同じ操作を試して比較したいですね。'))],
            usage=dict(prompt_tokens=100,completion_tokens=30,total_tokens=130)))
    a=anthropic.Anthropic(api_key='mock-not-a-real-key',max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(claude)))
    o=openai.OpenAI(api_key='mock-not-a-real-key',max_retries=0,
        http_client=openai.DefaultHttpxClient(transport=httpx.MockTransport(openai_reply)))
    return o,a,requests
