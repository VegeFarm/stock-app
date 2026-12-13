"""Mac mini FastAPI relay extension (not imported by Streamlit).
Install on the existing relay and call install_market_routes(app, token_provider, shared_token).
The token_provider is the relay's existing synchronous function returning a Naver OAuth token string.
"""
from collections import defaultdict
from threading import RLock
from hmac import compare_digest
import requests
import os
from copy import deepcopy
import re
import time
import json
import tempfile
from pathlib import Path
from datetime import datetime

API=os.environ.get('NAVER_COMMERCE_BASE_URL','https://api.commerce.naver.com/external').rstrip('/')


def install_market_routes(app, token_provider, shared_token):
    from fastapi import Header, HTTPException
    if not isinstance(shared_token,str) or not shared_token:
        raise ValueError('RELAY_SHARED_TOKEN required')
    lock=RLock()
    request_lock=RLock()
    last_started=None
    def auth(authorization):
        if not compare_digest(authorization or '', 'Bearer '+shared_token):
            raise HTTPException(401,'Unauthorized')
    def number(x):
        s=str(x)
        if not s.isdigit() or int(s)<=0: raise HTTPException(400,'Invalid product or option number')
        return s
    def api(method,path,body=None):
        # Limit market API starts to one per second, shared across market requests.
        # No automatic retry of writes (or 429); the caller must inspect actual state.
        nonlocal last_started
        with request_lock:
            token=token_provider()
            if not isinstance(token,str) or not token: raise HTTPException(503,'Naver token unavailable')
            if last_started is not None:
                delay=1.0-(time.monotonic()-last_started)
                if delay>0: time.sleep(delay)
            last_started=time.monotonic()
            try:
                response=requests.request(method,API+path,headers={'Authorization':'Bearer '+token},json=body,timeout=30)
            except requests.RequestException:
                raise HTTPException(502,'Naver connection failed. Verify actual stock before retrying.')
        if not response.ok:
            headers=getattr(response,'headers',{})
            trace=headers.get('GNCP-GW-Trace-ID','')
            if response.status_code==429:
                hint=headers.get('Retry-After','')
                raise HTTPException(429,f'네이버 API 호출 제한(429). 자동 재시도하지 않습니다. 실제 반영 여부를 확인하세요. Retry-After={hint}; trace={trace}')
            raise HTTPException(502,f'Naver HTTP {response.status_code}; trace={trace}')
        if not response.content: return {}
        return response.json()
    def backup_structure(p,data):
        # Local seller-controlled backups, never returned to the caller.
        path=Path(os.environ.get('MARKET_STRUCTURE_BACKUP_DIR') or str(Path(__file__).resolve().parent/'market_structure_backups'))
        name=None
        try:
            path.mkdir(mode=0o700,parents=True,exist_ok=True)
            fd,name=tempfile.mkstemp(dir=path,prefix=f"{p}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_",suffix='.json')
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump(data,f,ensure_ascii=False,indent=2)
                f.flush(); os.fsync(f.fileno())
        except Exception:
            if name:
                try: os.unlink(name)
                except OSError: pass
            raise HTTPException(500,'상품정보 백업 실패: 수정하지 않았습니다. 중계서버 백업 폴더를 확인하세요.')
    def read_one(p, full=False):
        p=number(p)
        data=api('GET',f'/v2/products/channel-products/{p}')
        origin=data.get('originProduct') or {}; channel=data.get('smartstoreChannelProduct') or {}
        # The channel detail can omit the origin ID; resolve through official list query if necessary.
        oid=data.get('originProductNo') or origin.get('originProductNo') or channel.get('originProductNo')
        if not oid:
            result=api('POST','/v1/products/search',{'searchKeywordType':'CHANNEL_PRODUCT_NO','channelProductNos':[int(p)],'page':1,'size':10})
            for product in result.get('contents',[]):
                for c in product.get('channelProducts',[]):
                    if str(c.get('channelProductNo'))==p:
                        oid=product.get('originProductNo') or c.get('originProductNo')
                        break
                if oid: break
        if not oid: raise HTTPException(422,'Could not resolve originProductNo from channelProductNo')
        info=(origin.get('detailAttribute') or {}).get('optionInfo') or {}
        groups=info.get('optionCombinationGroupNames') or {}
        if not str(groups.get('optionGroupName1') or '').strip().startswith('상품 골라담기'):
            raise HTTPException(422,'Product option group is not 상품 골라담기')
        if any(groups.get(k) for k in ('optionGroupName2','optionGroupName3','optionGroupName4')):
            raise HTTPException(422,'Only single-group combination options are supported in V1')
        rows=[]
        for o in info.get('optionCombinations') or []:
            label=o.get('optionName1')
            if not label or not isinstance(o.get('stockQuantity'),int): raise HTTPException(422,'Malformed option')
            rows.append({'product':p,'origin':number(oid),'id':number(o.get('id')),'label':label,'stock':o['stockQuantity'],'price':o.get('price',0),'enabled':o.get('usable',True) is True,'base':origin.get('salePrice')})
        if not rows: raise HTTPException(422,'No combination options')
        return (rows,data) if full else rows
    @app.post('/naver/market/options/read')
    def market_options_read(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        products=body.get('products')
        if not isinstance(products,list) or not 1<=len(products)<=20 or len({str(p) for p in products})!=len(products): raise HTTPException(400,'Invalid products')
        with lock:
            return {'ok':True,'options':[o for p in products for o in read_one(p)]}
    @app.post('/naver/market/options/update')
    def market_options_update(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        changes=body.get('changes')
        if not isinstance(changes,list) or not 1<=len(changes)<=500: raise HTTPException(400,'Invalid changes')
        grouped=defaultdict(list); seen=set()
        for c in changes:
            p,i=number(c.get('product')),number(c.get('id'))
            if (p,i) in seen or type(c.get('stock')) is not int or type(c.get('expected')) is not int or not 0<=c['stock']<=99999999: raise HTTPException(400,'Invalid or duplicated stock change')
            seen.add((p,i)); grouped[p].append(c)
        with lock:
            # All products must pass preflight before any write. Re-read each immediately before updating.
            def build(p,cs):
                current={o['id']:o for o in read_one(p)}; out=[]; origin=None
                for c in cs:
                    o=current.get(str(c['id']))
                    if not o or o['label']!=c.get('label') or o['origin']!=str(c.get('origin')) or o['stock']!=c['expected']:
                        raise HTTPException(409,'Option ID/name/stock changed. Refresh and verify stock; do not blindly retry.')
                    origin=o['origin']; out.append({'id':int(o['id']),'stockQuantity':c['stock']})
                return origin,out
            for p,cs in grouped.items(): build(p,cs)
            completed=[]
            for p,cs in grouped.items():
                try:
                    origin,opts=build(p,cs)
                    api('PUT',f'/v1/products/origin-products/{origin}/option-stock',{'optionInfo':{'optionCombinations':opts}})
                    completed.append(p)
                except HTTPException as e:
                    raise HTTPException(e.status_code, f'Completed channel products: {completed}; current result uncertain: {p}; {e.detail}')
            return {'ok':True,'sent':len(changes),'completed':completed}

    @app.post('/naver/market/options/price-stock')
    def market_price_stock(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        changes=body.get('changes')
        if not isinstance(changes,list) or not 1<=len(changes)<=500: raise HTTPException(400,'Invalid changes')
        grouped=defaultdict(list); seen=set()
        for c in changes:
            if not isinstance(c,dict): raise HTTPException(400,'Invalid change')
            p,i=number(c.get('product')),number(c.get('id')); number(c.get('origin'))
            if (p,i) in seen or type(c.get('enabled')) is not bool or not isinstance(c.get('label'),str): raise HTTPException(400,'Invalid or duplicate option')
            for k in ('base','expected_stock','stock','expected_price','price'):
                if type(c.get(k)) is not int: raise HTTPException(400,'Invalid integer')
            if not 1<=c['base']<=999999990 or not all(0<=c[k]<=99999999 for k in ('stock','expected_stock')) or not all(-99999999<=c[k]<=99999999 for k in ('price','expected_price')): raise HTTPException(400,'Invalid amount')
            if c['price']==c['expected_price'] and c['stock']==c['expected_stock']: raise HTTPException(400,'No change')
            seen.add((p,i)); grouped[p].append(c)
        if len(grouped)>3: raise HTTPException(400,'Too many category products')
        expected_options=body.get('expected_options')
        if expected_options is not None:
            if not isinstance(expected_options,dict) or set(expected_options)!=set(grouped): raise HTTPException(400,'Invalid expected categories')
            for p,rs in expected_options.items():
                if not isinstance(rs,list) or not 1<=len(rs)<=500: raise HTTPException(400,'Invalid expected options')
                ids=set()
                for r in rs:
                    if not isinstance(r,dict) or not isinstance(r.get('label'),str) or type(r.get('enabled')) is not bool or type(r.get('stock')) is not int or type(r.get('price')) is not int: raise HTTPException(400,'Invalid expected option')
                    i=number(r.get('id'))
                    if i in ids: raise HTTPException(400,'Duplicate expected option')
                    ids.add(i)
        def build(p,cs):
            rows=read_one(p); current={r['id']:r for r in rows}; targets={r['id']:r['price'] for r in rows}; opts=[]; base=rows[0]['base']; origin=rows[0]['origin']; price_changed=False
            if expected_options is not None:
                fields=('id','label','stock','price','enabled')
                def sig(rs): return {str(r['id']):tuple(r[k] for k in fields[1:]) for r in rs}
                if len(current)!=len(rows) or sig(rows)!=sig(expected_options[p]):
                    raise HTTPException(409,'엑셀 이후 카테고리 옵션 정보 변경. 최신 엑셀로 다시 확인하세요.')
            for c in cs:
                r=current.get(str(c['id']))
                if not r or any(r[k]!=c[v] for k,v in [('origin','origin'),('label','label'),('base','base'),('enabled','enabled'),('price','expected_price'),('stock','expected_stock')]): raise HTTPException(409,'Option/base/price/stock changed. Refresh and review.')
                item={'id':int(r['id'])}
                if c['price']!=r['price']:
                    low=base if base<2000 else (base+1)//2; high=base*2 if base<10000 else base*3//2
                    if not low<=base+c['price']<=high or base+c['price']<10: raise HTTPException(400,'Option price outside allowed range')
                    item['price']=c['price']; targets[r['id']]=c['price']; price_changed=True
                if c['stock']!=r['stock']: item['stockQuantity']=c['stock']
                opts.append(item)
            if price_changed and 0 not in targets.values(): raise HTTPException(400,'At least one zero-price option is required')
            payload={'optionInfo':{'optionCombinations':opts}}
            if price_changed: payload['productSalePrice']={'salePrice':base}
            return origin,payload
        with lock:
            for p,cs in grouped.items(): build(p,cs)
            completed=[]
            for p,cs in grouped.items():
                try:
                    origin,payload=build(p,cs)
                    api('PUT',f'/v1/products/origin-products/{origin}/option-stock',payload)
                    after={r['id']:r for r in read_one(p)}
                    for c in cs:
                        r=after.get(str(c['id']))
                        if not r or any(r[k]!=c[k] for k in ('origin','label','base','enabled','price','stock')): raise HTTPException(409,'Write sent but verification differs; inspect actual seller-center stock/price')
                    completed.append(p)
                except HTTPException as e: raise HTTPException(e.status_code,f'Completed: {completed}; current product {p}, result uncertain. {e.detail}')
            return {'ok':True,'sent':len(changes),'completed':completed}

    @app.post('/naver/market/options/structure-v2')
    def market_options_structure(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        # Full-product PUT is opt-in until the seller verifies a test product.
        if os.environ.get('MARKET_ENABLE_STRUCTURE_EDIT','').strip()!='1':
            raise HTTPException(403,'Full option editing is disabled. Test a non-live product before enabling.')
        p=number(body.get('product'))
        dry_run=body.get('dry_run',False)
        if type(dry_run) is not bool: raise HTTPException(400,'Invalid dry_run')
        expected,desired=body.get('expected'),body.get('desired')
        if not isinstance(expected,list) or not isinstance(desired,list) or not 1<=len(expected)<=500 or not 1<=len(desired)<=500:
            raise HTTPException(400,'Invalid full option list')
        def clean(r, allow_new):
            if not isinstance(r,dict): raise HTTPException(400,'Invalid option')
            i=r.get('id'); name=r.get('label'); q=r.get('stock'); price=r.get('price'); enabled=r.get('enabled')
            if i is None and allow_new: pass
            else: i=number(i)
            if not isinstance(name,str) or not name.strip() or len(name)>50 or any(x in name for x in ('\r','\n','\t')) or type(q) is not int or not 0<=q<=99999999 or type(price) is not int or not -99999999<=price<=99999999 or type(enabled) is not bool:
                raise HTTPException(400,'Invalid option fields')
            return {'id':i,'label':name,'stock':q,'price':price,'enabled':enabled}
        expected=[clean(r,False) for r in expected]; desired=[clean(r,True) for r in desired]
        old={r['id']:r for r in expected}; kept={r['id']:r for r in desired if r['id'] is not None}
        if len(old)!=len(expected) or len(kept)!=sum(r['id'] is not None for r in desired) or not set(kept)<=set(old) or len({r['label'].strip() for r in desired})!=len(desired):
            raise HTTPException(400,'Duplicate or foreign option')
        def unnumber(label): return re.sub(r'^\s*\d+\s*[.)]\s*','',label).strip()
        for i,r in old.items():
            n=kept.get(i)
            if n is None or unnumber(n['label'])!=unnumber(r['label']):
                if r['stock']!=0: raise HTTPException(409,'Set deleted or substantively renamed option stock to zero first')
            if n and any(n[k]!=r[k] for k in ('stock','price','enabled')): raise HTTPException(400,'Stock/price/usable edits must not be mixed with structural edits')
        for r in desired:
            if r['id'] is None and (r['stock']!=0 or r['label'] in {o['label'] for o in expected}):
                raise HTTPException(400,'New options must have zero stock and a new name')
        if expected==desired: raise HTTPException(400,'No structural changes')
        with lock:
            rows,data=read_one(p,full=True)
            current=[clean(r,False) for r in rows]
            if {r['id']:r for r in current}!=old: raise HTTPException(409,'Options or stock changed. Refresh and review.')
            origin=data.get('originProduct'); channel=data.get('smartstoreChannelProduct')
            if not isinstance(origin,dict) or not isinstance(channel,dict) or not origin.get('detailAttribute'):
                raise HTTPException(422,'Full product detail not available')
            base=origin.get('salePrice')
            if type(base) is not int or base<=0: raise HTTPException(422,'Invalid base sale price')
            if body.get('base') is not None and body['base']!=base: raise HTTPException(409,'Base price changed; refresh')
            # Keep all returned product fields. No partial request to a full PUT.
            payload={'originProduct':deepcopy(origin),'smartstoreChannelProduct':deepcopy(channel)}
            if data.get('windowChannelProduct'):
                raise HTTPException(422,'Multi-channel product not supported by this option editor')
            info=payload['originProduct']['detailAttribute']['optionInfo']
            if any(info.get(k) for k in ('optionSimple','optionStandards','optionCustom')):
                raise HTTPException(422,'Only one combination option group is supported')
            # No implicit edits of SKU-connected or fulfillment-managed options.
            for o in info['optionCombinations']:
                if any(v for k,v in o.items() if 'sku' in k.lower() or 'fulfillment' in k.lower()):
                    raise HTTPException(422,'SKU/fulfillment option not supported')
            delivery=origin.get('deliveryInfo') or {}
            if delivery.get('deliveryAttributeType') not in (None,'NORMAL','TODAY','OPTION_TODAY'):
                raise HTTPException(422,'Special delivery type not supported by full option editor')
            originals={str(o['id']):o for o in info['optionCombinations']}
            options=[]
            for r in desired:
                if r['id'] is None:
                    o={'optionName1':r['label'],'stockQuantity':0,'price':r['price'],'usable':r['enabled']}
                else:
                    o=deepcopy(originals[r['id']]); o['optionName1']=r['label']
                options.append(o)
            info['optionCombinations']=options
            # Naver documents omission of detailContent as preserving the existing editor content.
            payload['originProduct'].pop('detailContent',None)
            if dry_run: return {'ok':True,'dry_run':True,'base':base}
            backup_structure(p,data)
            api('PUT',f'/v2/products/channel-products/{p}',payload)
            # Never retry or overwrite a potentially newer stock quantity.
            after,after_data=read_one(p,full=True)
            signature=lambda rs: sorted((r['label'],r['stock'],r['price'],r['enabled']) for r in rs)
            by_label={r['label']:r for r in after}
            if signature(after)!=signature(desired) or any(r['id'] is not None and by_label.get(r['label'],{}).get('id')!=r['id'] for r in desired):
                raise HTTPException(409,'Write sent, but option list, IDs or stock differ. Inspect seller center before retry.')
            after_origin=after_data.get('originProduct') or {}
            after_channel=after_data.get('smartstoreChannelProduct') or {}
            for key in ('name','salePrice','images','deliveryInfo','detailContent','leafCategoryId'):
                if key in origin and origin[key]!=after_origin.get(key):
                    raise HTTPException(409,'Write sent, but product field changed: '+key+'; inspect seller center')
            for key in ('channelProductName','storeKeepExclusiveProduct','naverShoppingRegistration','channelProductDisplayStatusType'):
                if key in channel and channel[key]!=after_channel.get(key):
                    raise HTTPException(409,'Write sent, but channel field changed: '+key+'; inspect seller center')
            return {'ok':True,'options':after}

    @app.post('/naver/market/options/structure')
    def market_options_structure_legacy(body:dict, authorization:str=Header(default='')):
        auth(authorization)
        # Old clients retain the old conservative all-zero constraint.
        if any(r.get('stock') for r in body.get('expected',[]) if isinstance(r,dict)):
            raise HTTPException(409,'Legacy editor requires all option stock zero; update Render first')
        return market_options_structure(body,authorization)

