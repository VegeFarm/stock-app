"""Offline regression tests; no Naver/Telegram network calls."""
import ast
import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
import market
import market_allocation as a


def matcher(text):
    return ('엔다이브','엔다이브' in text,None)


class AllocationTests(unittest.TestCase):
    def setUp(self):
        self.option={'product':'111','id':'22','label':'01. 엔다이브 1통','category':'생허브·시트러스','stock':0,'enabled':True,'origin':'999'}
        self.product={'name':'엔다이브','keyword':'엔다이브','allocation':{'enabled':True,'rate':20,'cap':20,'binding':a.binding(self.option)}}
        self.cfg={'products':[self.product], 'rules':{'엔다이브':[{'keyword':k,'mode':'map','table':{'1':v,'2':v2}} for k,v,v2 in [('1kg',1,4),('500g',3,5),('100g',5,20)]]}}
        self.mc={'categories':{'생허브·시트러스':'111'},'options':[self.option]}
        self.ctx=(matcher,{}, {'엔다이브':{'통':100}},[])

    def rows(self,vals):
        return [{'상품명':f'채소팜 엔다이브 {s}', '증감':q,'기존재고':10,'최종재고':10+q,'원천상품':'엔다이브'} for s,q in zip(['1kg','500g','100g'],vals)]

    def calculate(self,vals,stock,expected,remain):
        self.option['stock']=stock
        r,inc,notes=a.plan(self.cfg,self.mc,[self.option],self.rows(vals),{'엔다이브':1},self.ctx)
        self.assertEqual(inc.get(('111','22'),0),expected,notes)
        self.assertEqual([x['증감'] for x in r],remain,notes)
        self.assertEqual(sum(q*s for q,s in zip(vals,[1000,500,100])),sum(q*s for q,s in zip(remain,[1000,500,100]))+100*expected)

    def test_map_and_caps(self):
        for vals,stock,expected,remain in [([1,3,5],0,6,[1,2,4]),([4,5,20],0,17,[4,5,3]),([1,3,5],17,3,[1,3,2]),([1,3,5],20,0,[1,3,5]),([1,3,5],25,0,[1,3,5])]:
            with self.subTest(vals=vals,stock=stock): self.calculate(vals,stock,expected,remain)

    def test_floor_off_and_duplicates(self):
        self.product['allocation']['rate']=0.5
        self.calculate([1,3,5],0,0,[1,3,5])
        self.product['allocation']['rate']=20
        duplicate={**self.option,'id':'23'}
        _,inc,_=a.plan(self.cfg,self.mc,[self.option,duplicate],self.rows([1,3,5]),{'엔다이브':1},self.ctx)
        self.assertFalse(inc)
        self.assertTrue(a.sync(self.cfg,{'options':[self.option,duplicate]},matcher))
        self.assertFalse(self.product['allocation']['enabled'])
        self.assertIn('엔다이브',a.eligible(self.cfg,self.mc,matcher))
        self.calculate([1,3,5],0,0,[1,3,5])

    def test_combined(self):
        self.option['stock']=10
        r,w=a.combined_display(self.cfg,{'엔다이브':'2kg'},[self.option],self.ctx, [{'name':'채소팜 엔다이브 1kg','stockQuantity':2}])
        self.assertEqual(r['엔다이브'],'3kg'); self.assertFalse(w)

    def test_unrepresentable_preserves_normal(self):
        rows=self.rows([1,0,0])[:1]
        r,inc,notes=a.plan(self.cfg,self.mc,[self.option],rows,{'엔다이브':1},self.ctx)
        self.assertFalse(inc); self.assertEqual(r,rows); self.assertIn('정수',notes[0])

    def test_workbook_and_live_plan(self):
        # Exercise actual nested stock.py helpers without starting Streamlit UI.
        import stock
        source=Path(stock.__file__).read_text(encoding='utf-8')
        tree=ast.parse(source)
        fn=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='render_bulk_stock_page')
        fn.body=fn.body[:next(i for i,x in enumerate(fn.body) if isinstance(x,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='cfg' for t in x.targets))]
        fn.body.append(ast.Return(value=ast.Call(func=ast.Name(id='locals',ctx=ast.Load()),args=[],keywords=[])))
        ns=vars(stock).copy()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'STOCKAPP_DATA_DIR':tmp}), patch.dict(sys.modules,{'streamlit':types.ModuleType('streamlit')}):
            exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),stock.__file__,'exec'),ns)
            h=ns['render_bulk_stock_page']({'build_mapping_matcher':lambda _:matcher,'load_mapping_rules':lambda:[], 'read_total_unit_rules':lambda _:self.ctx[1:], 'load_rules_text':lambda:''})
        wb=Workbook(); ws=wb.active
        ws.append(['상품번호','상품명','재고수량','옵션명','옵션번호','옵션값','옵션 재고수량','옵션 사용여부'])
        for i,name in enumerate(['1kg','500g','100g'],1): ws.append([i,f'채소팜 엔다이브 {name}',10])
        ws.append([111,'천원의 장보기',7,'상품 골라담기','22\n23','01. 엔다이브 1통\n02. 다른 상품 50g','0\n7','Y\nY'])
        f=io.BytesIO(); wb.save(f)
        with patch.object(market,'load_config',return_value=self.mc):
            updated,df,missing,changed,notes=h['update_workbook_bytes'](f.getvalue(),self.cfg,{'엔다이브':1})
            out=load_workbook(io.BytesIO(updated)).active
            self.assertEqual([out.cell(i,3).value for i in (2,3,4)],[11,12,14])
            self.assertEqual(out.cell(5,7).value,'6\n7'); self.assertEqual(out.cell(5,3).value,7)
            self.assertEqual(len(df),4); self.assertFalse(len(missing)); self.assertIn('+6통',notes[0])
            self.product['allocation']['rate']=0.5
            updated,df,missing,changed,notes=h['update_workbook_bytes'](f.getvalue(),self.cfg,{'엔다이브':1})
            self.assertEqual(load_workbook(io.BytesIO(updated)).active.cell(5,7).value,'0\n7')
            self.assertEqual(load_workbook(io.BytesIO(changed)).active.max_row,4)
        import pandas as pd
        self.product['allocation']['rate']=20
        normal=pd.DataFrame([{'originProductNo':i,'channelProductNo':i,'name':f'채소팜 엔다이브 {s}','stockQuantity':10} for i,s in enumerate(['1kg','500g','100g'],1)])
        _,changes,missing=h['apply_actions_to_products_df'](normal,self.cfg,{'엔다이브':1},include_zero=True)
        rows,inc,notes=h['allocation_plan'](self.cfg,self.mc,[self.option],changes.to_dict('records'),{'엔다이브':1},missing)
        self.assertEqual(inc,{('111','22'):6}); self.assertEqual([r['최종재고'] for r in rows],[11,12,14])
        self.assertEqual(h['build_auto_memo_text'](['엔다이브'],{'엔다이브':1}),'엔다이브 - 1')
        calls=[]
        plan=([self.option],pd.DataFrame(rows),missing,inc,notes)
        # Replace closure dependencies with mocked network functions through cell contents.
        fn=h['commit_live_plan']; cells=dict(zip(fn.__code__.co_freevars,fn.__closure__))
        cells['push_stock_updates'].cell_contents=lambda df: (calls.append(('normal',len(df))) or {'sent':len(df)})
        with patch.object(market,'push_live_options',side_effect=lambda options,increments: (calls.append(('market',increments)) or {'sent':len(increments)})):
            summary=fn(plan)
        self.assertEqual(calls,[('normal',3),('market',{('111','22'):6})]); self.assertIn('장보기 배분 완료',summary)


if __name__=='__main__': unittest.main(verbosity=2)
