"""Small session-only topic controls, independent of LLM/TTS/vision workers."""
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

SLIME=re.compile(r'スライム|粘体|\bslimes?\b|(?<![ぁ-ゖ一-龥ァ-ヶ])すらいむ(?![ぁ-ゖ])',re.I)


@dataclass(frozen=True)
class TopicPolicy:
    blocked: tuple=()

    def contains(self,text):
        return any(bool(SLIME.search(text)) if term=='スライム' else term.casefold() in text.casefold() for term in self.blocked)

    def prompt_history(self,history):
        result=[]
        for item in history:
            if item['speaker'] in ('host_a','host_b'):
                if self.contains(item['text']):continue
                if any(old['speaker'] in ('host_a','host_b') and SequenceMatcher(None,old['text'],item['text']).ratio()>.9 for old in result[-6:]):continue
            result.append(item)
        return compact_history(result)

    def prompt(self):
        if not self.blocked:return ''
        return ('【現在のプレイヤーの話題修正・このセッションで解除されるまで有効】'+
            '終了した話題='+repr(list(self.blocked))+'。次の台詞から、この話題・別表記・連想・料理や画面の例えを持ち込まない。'
            '終了した語を復唱して了承しない。本人が新しく示した内容や相方の別の話へ自然に返す。')

    def guard(self,text,speaker,history):
        if not self.contains(text):return text
        # Do not reissue an API call or synthesize a forbidden response. This is
        # a complete sentence fallback, never word deletion from an utterance.
        variants={
            'host_a':('わかりました。今の話を聞いています。',
                   'その話題はいったん置きましょう。'),
            'host_b':('新しい話題について考えましょう。',
                      '了解しました。今の話に戻りましょう。')}
        choices=variants[speaker]
        for value in choices:
            if not self.contains(value) and not any(h['text']==value for h in history[-3:]):return value
        return next((v for v in choices if not self.contains(v)),'了解しました。')


def topic_policy(history):
    blocked=set()
    for item in history:
        if item['speaker']!='host':continue
        text=item['text']
        terms=set(re.findall(r'([一-龥ァ-ヶーA-Za-z0-9]{1,16})の(?:話|ネタ|談義|例え)',text))
        if SLIME.search(text):terms.add('スライム')
        for term in terms:
            aliases=r'(?:スライム|粘体|slime|すらいむ)' if term=='スライム' else re.escape(term)
            if re.search(aliases+r'(?:の)?(?:話|ネタ|談義|例え)?[^。！？!?\n]{0,12}(?:再開|戻ろ|してもいい|していい|解禁)',text,re.I):
                blocked.discard(term)
            elif re.search(aliases+r'(?:の)?(?:話|ネタ|談義|例え)[^。！？!?\n]{0,14}(?:もう(?:ええ|いい)|やめ|止め|しなく|しない|控え|ばか|ばっか|飽き)',text,re.I):
                blocked.add(term)
    return TopicPolicy(tuple(sorted(blocked)))


def repetition_hint(history):
    recent=[h['text'] for h in history if h['speaker'] in ('host_a','host_b')][-14:]
    if len(recent)<6:return ''
    counts=Counter(word for text in recent for word in set(re.findall(r'[ァ-ヶー]{2,}|[一-龥]{2,}',text)))
    repeated=[word for word,n in counts.most_common(5) if n>=len(recent)*.6]
    if not repeated:return ''
    return ('【最近の反復語・人格設定ではない】'+repr(repeated)+
        '。別の話や画面をこの語の連想へ変換しない。同じ状況の実況や話題の継続は自由で、回数だけで話題変更しない。')



def compact_history(history):
    """Near-duplicate replies are removed upstream; retain user context here.

    No fixed food, military or character theme receives special treatment.
    """
    return history
