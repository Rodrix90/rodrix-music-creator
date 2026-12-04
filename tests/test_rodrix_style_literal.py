"""Offline tests of actual AST-extracted app functions; no import of app or network."""
from __future__ import annotations
import ast, pathlib, re, unittest
from typing import Optional
ROOT = pathlib.Path(__file__).resolve().parents[1]

class HTTPException(Exception):
    def __init__(self, status_code, detail):
        self.status_code, self.detail = status_code, detail
        super().__init__(detail)

def get_functions():
    tree = ast.parse((ROOT / 'app.py').read_text(encoding='utf-8-sig'))
    names = {'_rodrix_style_is_literal','_rodrix_literal_text','_rodrix_literal_pipeline','_sanitize_artist_names_for_udio','resolve_final_udio_style_pipeline'}
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == names
    scope = {'re': re, 'Optional': Optional, 'HTTPException': HTTPException}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'<isolated rodrix>','exec'),scope)
    return scope

class LiteralStyleTests(unittest.TestCase):
    def setUp(self): self.f = get_functions()
    def test_styles(self):
        styles = ['christian quartet vocal, bajo, baritono, tenor, alto, piano, 80 bpm,',
                  'Traditional Argentine tango, bandoneon, piano, violin, double bass, 65 BPM',
                  'Acoustic rock, acoustic guitar only, male baritone vocals, 95 BPM',
                  'Solo classical piano, instrumental, no vocals, 60 BPM',
                  'Traditional four-part male vocal quartet, bass, baritone, first tenor, second tenor, a cappella, no instruments, 75 BPM',
                  'Traditional jazz trio, acoustic piano, upright bass, brushed drums, 110 BPM',
                  'Progressive house, synthesizers, electronic drums, 128 BPM']
        for raw in styles:
            with self.subTest(raw=raw):
                context={'fidelity_mode':'strict','user_prompt':raw,'selected_instruments':['electric guitar'],'harmony_clauses':['modern pop']}
                out=self.f['resolve_final_udio_style_pipeline'](style='unexpected old style',final_lyrics='Test words',title='Test',exclude_styles='synths, drums',target_bpm=150,active_preset='juvenil',style_context=context)
                self.assertEqual(out['clean_positive_style'],raw)
                self.assertEqual(out['style_build']['style'],raw)
                self.assertEqual(out['provider_tags_str'],'synths, drums')
                self.assertEqual(out['final_lyrics'],'Test words')
                self.assertFalse(out['style_build']['truncated'])
    def test_no_contamination(self):
        f=self.f['resolve_final_udio_style_pipeline']
        for raw,tags in [('rock, drums, 99 bpm','piano'),('piano only, 60 bpm','')]:
            out=f(style=raw,final_lyrics='',style_context={'fidelity_mode':'strict','user_prompt':raw},exclude_styles=tags)
            self.assertEqual((out['clean_positive_style'],out['provider_tags_str']),(raw,tags))
    def test_rejects_unsupported_or_overflow(self):
        f=self.f['_rodrix_literal_text']
        for text,tags,kwargs in [('', '', {}),('x'*1001,'',{}),('x'*501,'',{'is_auto':True,'has_reference':True}),('piano','drums',{'minimax':True}),('piano','drums',{'is_auto':True}),('piano','',{'minimax':True,'is_auto':True}),('Coldplay','',{})]:
            with self.subTest(text=text[:30],kwargs=kwargs), self.assertRaises(HTTPException):
                f({'user_prompt':text},text,tags,**kwargs)
    def test_model_controls(self):
        f=self.f['_rodrix_style_is_literal']
        self.assertTrue(f({'fidelity_mode':'strict'}))
        for c in [None,{}, {'fidelity_mode':'balanced'}, {'fidelity_mode':'creative'}]: self.assertFalse(f(c))
    def test_payloads_suno(self):
        import textwrap
        app=(ROOT/'app.py').read_text(encoding='utf-8-sig')
        begin=app.index('        actual_style_weight = 0.85 if')
        end=app.index('        safe_diag_summary = {',begin)
        code=compile(textwrap.dedent(app[begin:end]),'<payload builder offline>','exec')
        raw='christian quartet vocal, bajo, baritono, tenor, alto, piano, 80 bpm,'
        for model in ['chirp-v6','chirp-v6-mini','chirp-v6-wild']:
            for auto,cover,instr in [(False,False,False),(False,True,False),(False,False,True),(True,False,False),(True,True,False)]:
                with self.subTest(model=model,auto=auto,cover=cover,instr=instr):
                    scope=dict(self.f, is_drum_solo=False,is_guitar_solo=False,is_bass_solo=False,
                               style_influence=25,weirdness=90,audio_influence=25,upload_url='https://example.invalid/audio' if cover else None,
                               literal_style=True,style_context={'user_prompt':raw,'fidelity_mode':'strict'},engine_id='udio_suno_v6',
                               is_instrumental=instr,is_auto_lyrics=auto,clean_positive_style=raw,title='Test',model=model,
                               final_lyrics='Test lyrics',provider_tags_str='' if auto else 'synths',vocal_gender='random',log_msg=lambda _:None)
                    exec(code,scope)
                    payload=scope['payload']
                    self.assertEqual(payload['style_weight'],1.0)
                    self.assertEqual(payload['weirdness_constraint'],0.0)
                    self.assertEqual(payload['model'],model)
                    if auto:
                        self.assertEqual(payload['prompt' if cover else 'gpt_description_prompt'],raw)
                        self.assertNotIn('tags',payload)
                    else:
                        self.assertEqual(payload['style'],raw)
                        self.assertEqual(payload['tags'],'synths')
                        self.assertEqual(payload['make_instrumental'],instr)
    def test_source_contracts(self):
        app=(ROOT/'app.py').read_text(encoding='utf-8-sig')
        html=(ROOT/'index.html').read_text(encoding='utf-8-sig')
        self.assertIn('actual_style_weight, actual_weirdness = 1.0, 0.0',app)
        self.assertEqual(app.count('if not literal_style and intelligent_production_engine is not None and eff_prod_profile != "standard":'),2)
        self.assertIn('payload["gpt_description_prompt"] = clean_positive_style',app)
        self.assertIn('const finalExclude = literalStyle ? manualExclude',html)
        self.assertIn('value="strict" selected',html)

if __name__=='__main__': unittest.main(verbosity=2)
