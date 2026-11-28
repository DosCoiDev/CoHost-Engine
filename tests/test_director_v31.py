from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch,MagicMock
import json,sys,time,copy
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main,director


def context(index=1,scene='combat',events=None,text='SCORE 100 TIME 01:23',enemies=2):
    return {'status':'fresh','observation_id':index,'captured_at':'2026-11-26T18:00:00+09:00','age_seconds':8,
        'observation':{'game':'synthetic','scene':scene,'enemy_count':enemies,'player_action':'attacking_possible',
            'on_screen_text':text,'event':'none','event_confirmed':False,'new_events':events or []}}


def append(history,text,obs,speaker='host_a'):
    item=director.annotate_turn(speaker,text,history,json.dumps(obs) if obs else None,time.monotonic()+30)
    history.append(item);return item


class DirectorV31Tests(TestCase):
    def test_ten_similar_frames_remain_background_even_with_new_ids_and_scores(self):
        history=[];modes=[]
        for i in range(10):
            obs=context(i+1,text=f'SCORE {100+i*10} TIME 01:{i:02}')
            for speaker,text in (('host_a','AIが撤退ばかり勧める隊長やったら困るな。'),('host_b','慎重さと責任転嫁は別物やからな。')):
                plan=director.plan_turn(history,obs);modes.append(plan['mode']);append(history,text,obs,speaker)
        self.assertEqual(modes,['free_chat']*20)

    def test_confirmed_game_over_is_adopted_once_then_partner_responds(self):
        h=[];append(h,'映画の話もおもろいな。',context())
        event=context(2,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        first=director.plan_turn(h,event);self.assertEqual(first['mode'],'event_reaction')
        line=director.qualify_observation_reference('映画のカメラワークは面白いな。',h,event)
        self.assertIn('ゲームオーバー',line);append(h,line,event)
        second=director.plan_turn(h,event);self.assertEqual(second['mode'],'partner_response')
        self.assertIn('言い換えて説明せず',second['instruction'])
        append(h,'立て直す時の役割分担が大事やな。',event,'host_b')
        self.assertEqual(director.plan_turn(h,event)['mode'],'free_chat')

    def test_unchanged_outcome_display_on_new_frame_is_not_reannounced(self):
        h=[];first=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER SCORE 120')
        append(h,'ゲームオーバーの表示が出てたな。',first)
        second=context(2,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER SCORE 140')
        self.assertEqual(director.plan_turn(h,second)['mode'],'partner_response')
        append(h,'次は仕切り直そか。',second,'host_b')
        self.assertNotEqual(director.plan_turn(h,second)['mode'],'event_reaction')

    def test_new_outcome_after_new_combat_can_be_adopted_again(self):
        h=[];over=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        append(h,'ゲームオーバーの表示やな。',over)
        append(h,'次は立て直そ。',context(2,'combat'),'host_b')
        self.assertEqual(director.plan_turn(h,context(3,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER'))['mode'],'event_reaction')

    def test_player_topic_change_wins_and_outcome_is_deferred_with_expiry(self):
        h=[{'speaker':'host','text':'画面はいったん置いといて、映画の話にしよう。'}]
        over=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        for speaker in ('host_a','host_b'):
            self.assertEqual(director.plan_turn(h,over)['mode'],'human_reply')
            append(h,'映画の変なAIの話やな。',over,speaker)
        plan=director.plan_turn(h,context(2,'combat'));self.assertEqual(plan['selected']['type'],'game_over')
        self.assertEqual(plan['selected']['source']['captured_at'],over['captured_at'])
        self.assertLessEqual(plan['selected']['expires_monotonic'],time.monotonic()+30)

    def test_expired_deferred_event_is_dropped(self):
        h=[{'speaker':'host','text':'映画の話しよう。'}];over=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        for speaker in ('host_a','host_b'):
            h.append(director.annotate_turn(speaker,'映画の話を続けるで。',h,json.dumps(over),time.monotonic()-.1))
        self.assertNotEqual(director.plan_turn(h,None)['mode'],'event_reaction')

    def test_possible_enemy_increase_is_optional_and_not_reoffered_for_same_signature(self):
        h=[];obs=context(1,events=[{'type':'enemy_increase_possible','confirmed':False}])
        plan=director.plan_turn(h,obs);self.assertEqual(plan['priority'],'normal');self.assertEqual(plan['mode'],'optional_visual')
        append(h,'さっきの冗談には一本取られたわ。',obs)
        self.assertEqual(director.plan_turn(h,context(2,events=[{'type':'enemy_increase_possible','confirmed':False}]))['mode'],'free_chat')

    def test_unconfirmed_outcome_never_gets_confirmed_reaction(self):
        obs=context(1,events=[{'type':'boss_defeated','confirmed':False}])
        plan=director.plan_turn([],obs);self.assertNotEqual(plan['mode'],'event_reaction')
        self.assertEqual(director.qualify_observation_reference('映画の話もええな。',[],obs),'映画の話もええな。')

    def test_major_scene_change_is_high_but_marked_possible(self):
        h=[];append(h,'装備の軽量化も悩ましいな。',context())
        plan=director.plan_turn(h,context(2,'loading'))
        self.assertEqual(plan['priority'],'high');self.assertFalse(plan['selected']['confirmed'])

    def test_context_keeps_background_timestamp_but_ends_with_conversation_decision(self):
        obs=context();h=[{'speaker':'host_a','text':'AIの隊長が慎重すぎるのも困るな。'}]
        msgs=director.build_messages('host_b','persona','shared','memory',h,'自律会話',obs,14,main.format_history)
        user=msgs[1]['content']
        self.assertIn('"observation_id": 1',user);self.assertIn(obs['captured_at'],user)
        self.assertLess(user.index('背景Observation'),user.index('直前の会話'))
        self.assertIn('free_chat',user);self.assertNotIn('『さっきの画面では』',user)

    def test_preparing_or_discarding_a_future_does_not_consume_event(self):
        h=[];event=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER');original=copy.deepcopy(event)
        a=director.prepare_decision(h,event,time.monotonic()+30);b=director.prepare_decision(h,event,time.monotonic()+30)
        self.assertEqual(a['selected']['key'],b['selected']['key']);self.assertEqual(h,[]);self.assertEqual(event,original)

    def test_deferred_event_deadline_is_carried_to_prepared_audio(self):
        h=[{'speaker':'host','text':'映画の話をして。'}];event=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        expiry=time.monotonic()+10
        for speaker in ('host_a','host_b'):
            decision=director.prepare_decision(h,event,expiry)
            h.append(director.annotate_turn(speaker,'映画の話に乗るで。',h,json.dumps(event),expiry,json.dumps(decision)))
        agent=MagicMock();agent.reply.return_value='ゲームオーバーの表示が出てたんやな。'
        prepared=main.generate_turn(agent,'host_a',h,'雑談',None,None)
        self.assertEqual(prepared.observation_id,1);self.assertEqual(prepared.observation_expires,expiry)
        self.assertEqual(json.loads(prepared.director_json)['selected']['type'],'game_over')

    def test_spoken_time_prefix_is_not_repeated_when_already_in_recent_dialogue(self):
        h=[{'speaker':'host_a','text':'さっきの画面では、敵が2体やったな。'}]
        value=director.qualify_observation_reference('今、敵が2体おるな。',h,context())
        self.assertTrue(value.startswith('取得時点では'));self.assertNotIn('今、',value)

    def test_event_epoch_does_not_produce_duplicate_scene_report_for_same_game_over(self):
        h=[];append(h,'部隊のAIの性格も大事や。',context())
        event=context(2,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        decision=director.prepare_decision(h,event,time.monotonic()+30)
        self.assertEqual([c['type'] for c in decision['pending']],['game_over'])

    def test_snapshot_annotation_does_not_change_at_commit_time(self):
        h=[];event=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        decision=director.prepare_decision(h,event,time.monotonic()+30)
        record=director.annotate_turn('host_a','ゲームオーバーの表示やな。',h,None,None,json.dumps(decision))
        self.assertEqual(record['director']['adopted_keys'],[decision['selected']['key']])

    def test_generic_movie_or_error_screen_chat_does_not_claim_visual_adoption(self):
        h=[];obs=context()
        record=append(h,'映画ならエラー画面も壮大に見せられるで。',obs)
        self.assertFalse(record['director']['adopted_screen'])
        self.assertEqual(director.plan_turn(h,obs)['mode'],'free_chat')

    def test_partner_gets_the_actual_latest_reaction_as_its_reply_target(self):
        h=[];event=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        append(h,'ゲームオーバーの表示やな。立て直す作戦を考えよ。',event)
        plan=director.plan_turn(h,event)
        self.assertEqual(plan['mode'],'partner_response')
        self.assertIn('立て直す作戦を考えよ',plan['instruction'])

    def test_observed_api_followup_does_not_invent_scripted_defeat_from_game_over(self):
        h=[];obs=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        append(h,'ゲームオーバーの表示やな。立て直す作戦を考えよ。',obs)
        actual='そのゲームオーバー、指定演出の一環やろな。やっぱり、次は攻撃パターンをあらかじめ学習しないとあかんわ。'
        guarded=director.qualify_observation_reference(actual,h,obs)
        self.assertNotIn('指定演出',guarded);self.assertIn('敗因までは分からへん',guarded)

    def test_nonvisual_expiry_fallback_does_not_claim_a_pending_event_was_spoken(self):
        h=[{'speaker':'host','text':'映画の話をして。'}]
        obs=context(1,'menu',[{'type':'game_over','confirmed':True}],text='GAME OVER')
        append(h,'映画のAIには変な癖があるな。',obs)
        record=director.annotate_turn('host_b','最新の画面情報を待ちながら雑談するで。',h,None)
        self.assertEqual(record['director']['adopted_keys'],[])
        self.assertEqual(record['director']['pending'],[])

    def test_clear_requires_readable_explicit_text_and_matching_evidence(self):
        obs=context(1,'menu',text='STAGE CLEAR')
        obs['observation'].update(event_text_clear=True,visual_evidence=['STAGE CLEAR'])
        plan=director.plan_turn([],obs)
        self.assertEqual(plan['selected']['type'],'stage_clear');self.assertTrue(plan['selected']['confirmed'])

    def test_score_or_unclear_clear_text_does_not_confirm_victory(self):
        for readable,evidence in ((False,['STAGE CLEAR']),(True,[])):
            obs=context(1,'menu',text='STAGE CLEAR')
            obs['observation'].update(event_text_clear=readable,visual_evidence=evidence)
            self.assertFalse((director.plan_turn([],obs)['selected'] or {}).get('confirmed',False))
