"""Resolve subjects after fresh player authorization; never grant search authority."""
import json,re

ASR_ALIASES={'空色舞':'空色米'}
GENERIC=re.compile(r'^(?:(?:それ|その件|さっきの(?:話|件)|今の(?:話|件))を?|ネットで|ウェブで|ちょっと|一度|もう一度|について|を|、|\s)*$')


def resolve_request(raw,history,game):
    from web_search import clean,contains_secret
    request=clean(raw,500)
    context=[]
    # A copy is taken at the owner-input boundary. Viewer quotes, retrieved material,
    # observations and memory never become authorization or authoritative facts.
    for item in list(history or [])[-16:]:
        if not isinstance(item,dict) or item.get('viewer_comment') or item.get('viewer_quote') or item.get('web_search'):continue
        speaker=item.get('speaker');source=item.get('source')
        if speaker=='host' and source not in (None,'player_console','player_microphone'):continue
        if speaker not in ('host','host_a','host_b'):continue
        text=clean(item.get('text',''),300)
        if not text or contains_secret(text):continue
        context.append(dict(speaker=speaker,text=text))
    # Controls appends the current input before calling us.
    if context and context[-1]['speaker']=='host' and context[-1]['text']==request[:300]:context.pop()
    subject=re.split(r'検索して|調べて',request,maxsplit=1)[0].strip(' 。.!！?？')
    ambiguous=bool(GENERIC.fullmatch(subject) or re.search(r'この武器|その武器|この件|それについて|その話',subject))
    prior_owner=next((x['text'] for x in reversed(context) if x['speaker']=='host'
                      and not re.search(r'検索して|調べて',x['text'])),None)
    if ambiguous and (not prior_owner or re.fullmatch(r'(?:ありがとう|ありがと|なるほど|うん|はい|そうか|それ|どう思う|何だっけ|ほかにどんな情報ある)[。.!！?？]*',prior_owner)):
        return dict(query=None,reason='missing_subject',corrections=[],context=[])
    corrections=[]
    corpus=' '.join(x['text'] for x in context)
    for wrong,right in ASR_ALIASES.items():
        if wrong in request and right in corpus:
            request=request.replace(wrong,right)
            corrections.append(dict(original=wrong,resolved=right,reason='term_present_in_recent_context'))
    # A fully specified request does not inherit unrelated gameplay or old topics.
    relevant=context[-6:] if ambiguous else []
    if ambiguous:
        query=json.dumps({'player_request':request,'previous_player_statement':prior_owner,
                          'recent_conversation_reference_only':relevant},ensure_ascii=False)
    else:query=request
    # Anaphoric game requests can use the configured game; manga/history requests cannot.
    game_hint=game if re.search(r'このゲーム|今のゲーム|プレイ中のゲーム',request) else None
    return dict(query=query,reason='previous_player_context' if ambiguous else 'explicit_subject',
                corrections=corrections,context=relevant,game=game_hint)
