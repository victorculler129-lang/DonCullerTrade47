import os, json, time, re, base64
from io import BytesIO
from datetime import datetime, timezone
from html import escape
import requests, numpy as np, pandas as pd, streamlit as st, websocket
from PIL import Image, ImageOps, UnidentifiedImageError

APP="DONCULLER-TRADER47"; VERSION="V21"
WS=os.getenv("DERIV_WS_URL","wss://api.derivws.com/trading/v1/options/ws/public")
OR_URL="https://openrouter.ai/api/v1/chat/completions"
MODEL=os.getenv("OPENROUTER_MODEL","nvidia/nemotron-3.5-super-vl:free").strip()
TF={"M1":60,"M5":300,"M15":900,"M30":1800,"H1":3600,"H4":14400,"D1":86400}
MIN_RR=1.5

st.set_page_config(page_title=APP,page_icon="🦁",layout="centered")
st.markdown("""<style>
.stApp{background:linear-gradient(180deg,#0c1f3a 0%,#070d1a 38%);color:#e8edf7}
header[data-testid="stHeader"]{background:transparent}
.block-container{max-width:560px;padding-top:1.2rem}
h1.brand{font-size:30px;font-weight:900;margin:0;color:#fff;letter-spacing:.3px}
h1.brand span{color:#2b9bff}
.pill{display:inline-block;border:1px solid #3a4666;border-radius:999px;padding:8px 18px;color:#9fb3c8;font-size:15px;margin:12px 0 4px}
.pill.on{color:#25d887;border-color:#1c7a55}
hr.sep{border:0;border-top:1px solid #2a3550;margin:18px 0}
h2.hero{font-size:30px;font-weight:900;line-height:1.15;color:#fff;margin:6px 0 10px}
p.lead{color:#8fa3bf;font-size:16px;line-height:1.6}
div[data-testid="stVerticalBlockBorderWrapper"]{background:#101a2b;border:1px solid #2a3550!important;border-radius:22px;padding:6px 8px}
h3.step{font-size:21px;font-weight:800;color:#fff;margin:4px 0 8px}
div[data-testid="stFileUploaderDropzone"]{border:2px dashed #3a4666;background:#0a1322;border-radius:16px}
div.stButton>button{background:linear-gradient(90deg,#1b6fe8,#2b9bff);color:#fff;border:0;border-radius:14px;min-height:52px;font-weight:800;font-size:17px;width:100%}
.warn{background:#251f13;border:1px solid #7a6233;border-radius:14px;padding:14px 16px;color:#f1d79a;font-size:15px;line-height:1.5;margin-top:12px}
.badge{display:inline-block;background:#12233d;color:#8fc2ff;font-weight:800;font-size:14px;border-radius:999px;padding:8px 14px;margin-bottom:12px;letter-spacing:.3px}
.badge.buy{background:#0f2e22;color:#25d887}.badge.sell{background:#34151b;color:#ff6874}.badge.wait{background:#33280f;color:#ffc857}
.report{background:#0a1322;border:1px solid #2a3550;border-radius:16px;padding:18px;font-size:16px;line-height:1.65;color:#e8edf7}
.report p{margin:0 0 10px}.report b{color:#fff}
.lv{display:flex;justify-content:space-between;border-bottom:1px solid #243049;padding:8px 0}
.lv span{font-weight:800}.e{color:#67e8f9}.s{color:#ff6874}.t{color:#25d887}
.chips{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:10px}
.chip{border:1px solid #2a3550;border-radius:14px;padding:14px;background:#0a1322;font-size:16px;color:#e8edf7}
.chip .ok{color:#25d887;font-weight:900}.chip .no{color:#ffc857;font-weight:900}
.foot{color:#6f819c;font-size:14px;text-align:center;line-height:1.6;margin:18px 6px}
</style>""",unsafe_allow_html=True)

# ---------------- motor ----------------
def deriv(payload,timeout=20):
    ws=None
    try:
        ws=websocket.create_connection(WS,timeout=timeout,enable_multithread=False)
        ws.send(json.dumps(payload)); end=time.time()+timeout
        while time.time()<end:
            msg=json.loads(ws.recv())
            if msg.get("error"): raise RuntimeError(msg["error"].get("message","Erro Deriv"))
            if msg.get("msg_type"): return msg
        raise RuntimeError("Tempo limite da Deriv.")
    except websocket.WebSocketBadStatusException as e:
        raise RuntimeError(f"Deriv recusou a ligação (HTTP {getattr(e,'status_code','?')}).") from e
    except (websocket.WebSocketException,OSError) as e:
        raise RuntimeError(f"Falha de ligação Deriv: {e}") from e
    finally:
        if ws:
            try: ws.close()
            except Exception: pass

@st.cache_data(ttl=900,show_spinner=False)
def symbols():
    x=deriv({"active_symbols":"brief","req_id":11}).get("active_symbols")
    if not isinstance(x,list) or not x: raise RuntimeError("A Deriv não devolveu instrumentos.")
    return x

def txt(x): return re.sub(r"\s+"," ",str(x or "")).strip()
def category(x):
    z=" ".join(txt(x.get(k)) for k in ("market_display_name","market","submarket_display_name","submarket","display_name")).lower()
    if "forex" in z: return "Forex"
    if any(k in z for k in ("synthetic","derived","continuous")): return "Índices sintéticos"
    if any(k in z for k in ("crypto","cryptocurrency")): return "Cripto"
    if any(k in z for k in ("commodity","metal")): return "Commodities e metais"
    if any(k in z for k in ("stock","indices","index","equities")): return "Índices e acções"
    return "Outros"
def label(x):
    return f"{txt(x.get('display_name') or x.get('underlying_symbol_name') or x.get('symbol'))} · {txt(x.get('underlying_symbol') or x.get('symbol'))}"

def candles(symbol,gran,count=300):
    msg=deriv({"ticks_history":symbol,"adjust_start_time":1,"count":count,"end":"latest","start":1,"style":"candles","granularity":gran,"req_id":12})
    rows=msg.get("candles")
    if not isinstance(rows,list) or len(rows)<100: raise RuntimeError("Velas insuficientes.")
    d=pd.DataFrame(rows)
    for c in ("open","high","low","close","epoch"): d[c]=pd.to_numeric(d[c],errors="coerce")
    d=d.dropna().sort_values("epoch").drop_duplicates("epoch").reset_index(drop=True)
    ok=(d.high>=d[["open","close","low"]].max(axis=1))&(d.low<=d[["open","close","high"]].min(axis=1))&(d.high>=d.low)
    d=d[ok].reset_index(drop=True)
    if len(d)<100: raise RuntimeError("Velas OHLC inválidas.")
    d=d.iloc[:-1].copy().reset_index(drop=True)
    age=time.time()-float(d.epoch.iloc[-1])
    if age>max(gran*2.5,900): raise RuntimeError("Dados demasiado antigos (mercado fechado?); análise cancelada.")
    return d,age

def add_v21(d):
    c,h,l=d.close,d.high,d.low
    up=h.diff(); dn=-l.diff()
    pdm=pd.Series(np.where((up>dn)&(up>0),up,0.0),index=d.index); mdm=pd.Series(np.where((dn>up)&(dn>0),dn,0.0),index=d.index)
    pdi=100*pdm.ewm(alpha=1/14,adjust=False).mean()/d.atr; mdi=100*mdm.ewm(alpha=1/14,adjust=False).mean()/d.atr
    dx=100*(pdi-mdi).abs()/(pdi+mdi).replace(0,np.nan)
    d["adx"]=dx.ewm(alpha=1/14,adjust=False).mean().fillna(0)
    d["ema200"]=c.ewm(span=200,adjust=False).mean()
    rg=h-l; d["jump5"]=(rg>3*rg.rolling(100,min_periods=20).median()).rolling(5,min_periods=1).max().fillna(0)
    return d

def indicators(d):
    d=d.copy(); c,h,l=d.close,d.high,d.low
    d["ema20"]=c.ewm(span=20,adjust=False).mean(); d["ema50"]=c.ewm(span=50,adjust=False).mean()
    delta=c.diff(); g=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
    loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
    d["rsi"]=(100-100/(1+g/loss.replace(0,np.nan))).fillna(50)
    d["macd"]=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
    d["macds"]=d.macd.ewm(span=9,adjust=False).mean()
    prev=c.shift(1); tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1)
    d["atr"]=tr.ewm(alpha=1/14,adjust=False).mean()
    d["fh"]=False; d["fl"]=False
    for i in range(2,len(d)-2):
        d.loc[i,"fh"]=h.iloc[i]>max(h.iloc[i-2],h.iloc[i-1],h.iloc[i+1],h.iloc[i+2])
        d.loc[i,"fl"]=l.iloc[i]<min(l.iloc[i-2],l.iloc[i-1],l.iloc[i+1],l.iloc[i+2])
    return add_v21(d)

def plan(d,force_side=None,v21=False):
    a,b=d.iloc[-1],d.iloc[-2]; price=float(a.close); atr=float(a.atr)
    if not np.isfinite(atr) or atr<=0: raise RuntimeError("ATR inválido.")
    buy=sell=0; br=[]; sr=[]
    if a.ema20>a.ema50 and price>a.ema20: buy+=2; br.append("EMA20/50 alinhadas para alta")
    if a.ema20<a.ema50 and price<a.ema20: sell+=2; sr.append("EMA20/50 alinhadas para baixa")
    if a.macd>a.macds: buy+=1; br.append("MACD positivo")
    elif a.macd<a.macds: sell+=1; sr.append("MACD negativo")
    if 50<a.rsi<68: buy+=1; br.append(f"RSI {a.rsi:.1f}")
    elif 32<a.rsi<50: sell+=1; sr.append(f"RSI {a.rsi:.1f}")
    if a.close>a.open and a.close>b.close: buy+=1; br.append("vela fechada compradora")
    elif a.close<a.open and a.close<b.close: sell+=1; sr.append("vela fechada vendedora")
    side="BUY" if buy>=3 and buy-sell>=2 else "SELL" if sell>=3 and sell-buy>=2 else "AGUARDAR"
    if force_side: side=force_side
    elif v21 and side!="AGUARDAR" and (a.adx<20 or a.jump5>0 or (side=="BUY" and price<a.ema200) or (side=="SELL" and price>a.ema200)): side="AGUARDAR"
    out=dict(side=side,buy=buy,sell=sell,price=price,atr=atr,rsi=float(a.rsi),ema20=float(a.ema20),ema50=float(a.ema50),
             macd=float(a.macd),macds=float(a.macds),br=br,sr=sr,lo=None,hi=None,entry=None,sl=None,tp=None,tp1=None,tp2=None,
             rr=None,rr1=None,rr2=None,obstacle=None,state="Sem operação validada",trigger="—",invalid="—",plan_quality="Sem plano")
    if side=="AGUARDAR": return out
    recent=d.iloc[-100:]; lows=recent.loc[recent.fl,"low"].tail(8); highs=recent.loc[recent.fh,"high"].tail(8)
    swinglo=float(lows.min()) if len(lows) else float(recent.low.tail(20).min())
    swinghi=float(highs.max()) if len(highs) else float(recent.high.tail(20).max())
    half=max(.12*atr,abs(price)*.00002)
    if side=="BUY":
        anchor=min(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=min(swinglo-.25*atr,lo-.8*atr); entry=(lo+hi)/2; risk=entry-sl
        if v21 and risk>2*atr: sl=entry-2*atr; risk=2*atr
        tp1=entry+MIN_RR*risk
        structural=sorted(set(float(x) for x in highs if float(x)>tp1)); tp2=structural[0] if structural else None
        oc=sorted(set(float(x) for x in highs if entry<float(x)<tp1)); obstacle=oc[0] if oc else None
        rr2=(tp2-entry)/risk if tp2 is not None else None
        trigger=f"Esperar recuo à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente comprador."
        invalid=f"Fecho abaixo de {sl:.5f} ou quebra do fundo estrutural."
        valid=sl<lo<hi<tp1; rr1=(tp1-entry)/risk
    else:
        anchor=max(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=max(swinghi+.25*atr,hi+.8*atr); entry=(lo+hi)/2; risk=sl-entry
        if v21 and risk>2*atr: sl=entry+2*atr; risk=2*atr
        tp1=entry-MIN_RR*risk
        structural=sorted((float(x) for x in lows if float(x)<tp1),reverse=True); tp2=structural[0] if structural else None
        oc=sorted((float(x) for x in lows if tp1<float(x)<entry),reverse=True); obstacle=oc[0] if oc else None
        rr2=(entry-tp2)/risk if tp2 is not None else None
        trigger=f"Esperar subida à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente vendedora."
        invalid=f"Fecho acima de {sl:.5f} ou quebra do topo estrutural."
        valid=tp1<lo<hi<sl; rr1=(entry-tp1)/risk
    if min(abs(price-lo),abs(price-hi))>1.25*atr:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
                   state="CENÁRIO EXPIRADO — não entrar; actualizar análise",trigger="Preço afastado da zona planeada. Esperar nova configuração.",
                   invalid=invalid,plan_quality="Expirado"); return out
    if not valid or not np.isfinite([entry,sl,tp1,rr1]).all() or risk<=0:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
                   state="Direcção identificada; plano sem níveis válidos",trigger=trigger,invalid=invalid,plan_quality="Rever níveis"); return out
    quality="Plano com obstáculo intermédio" if obstacle is not None else "Plano técnico disponível"
    out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
               state="ZONA PENDENTE — aguardar activação",trigger=trigger,invalid=invalid,plan_quality=quality)
    return out

def comment_image(img,meta,model):
    key=os.getenv("OPENROUTER_API_KEY","").strip()
    if not key: return None
    im=ImageOps.exif_transpose(img).convert("RGB"); im.thumbnail((1300,1300))
    b=BytesIO(); im.save(b,"JPEG",quality=82)
    prompt=(f"Comenta em português, até 4 frases, apenas o que vês no screenshot. Plataforma {meta['platform']}, activo Deriv {meta['display']}, timeframe {meta['tf']}. "
            f"Não alteres o sinal nem os níveis calculados a partir de OHLC. Não inventes dados.")
    payload={"model":model,"temperature":.1,"max_tokens":300,"messages":[{"role":"user","content":[{"type":"text","text":prompt},{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(b.getvalue()).decode()}}]}]}
    try:
        r=requests.post(OR_URL,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json","HTTP-Referer":"https://doncullertrade47.onrender.com","X-Title":APP},json=payload,timeout=(20,90))
        r.raise_for_status(); c=r.json()["choices"][0]["message"]["content"]
        t=" ".join(x.get("text","") for x in c if isinstance(x,dict)) if isinstance(c,list) else ("" if c is None else str(c))
        return t.strip() if t.strip() and t.strip().lower()!="none" else None
    except Exception: return None

def f(x): return "—" if x is None else f"{x:.5f}".rstrip("0").rstrip(".")

# ---------------- backtest (sem lookahead) ----------------
BT_FILL=10; BT_HOLD=48

def fetch_hist(symbol,gran,total):
    rows=[]; end="latest"; pages=0
    while len(rows)<total:
        msg=deriv({"ticks_history":symbol,"adjust_start_time":1,"count":5000,"end":end,"start":1,"style":"candles","granularity":gran,"req_id":12},timeout=30)
        c=msg.get("candles") or []
        if not c: break
        new_end=int(min(x["epoch"] for x in c))-1
        rows=c+rows
        if end!="latest" and new_end>=end: break
        end=new_end; pages+=1
        if pages>=40: break
        time.sleep(.3)
    d=pd.DataFrame(rows)
    if d.empty: raise RuntimeError("A Deriv não devolveu velas.")
    for c in ("open","high","low","close","epoch"): d[c]=pd.to_numeric(d[c],errors="coerce")
    d=d.dropna().sort_values("epoch").drop_duplicates("epoch").reset_index(drop=True)
    ok=(d.high>=d[["open","close","low"]].max(axis=1))&(d.low<=d[["open","close","high"]].min(axis=1))
    d=d[ok].iloc[:-1].tail(total).reset_index(drop=True)
    if len(d)<300: raise RuntimeError("Histórico insuficiente para backtest.")
    return d

def indicators_fast(d):
    d=d.copy(); c,h,l=d.close,d.high,d.low
    d["ema20"]=c.ewm(span=20,adjust=False).mean(); d["ema50"]=c.ewm(span=50,adjust=False).mean()
    delta=c.diff(); g=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
    loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
    d["rsi"]=(100-100/(1+g/loss.replace(0,np.nan))).fillna(50)
    d["macd"]=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
    d["macds"]=d.macd.ewm(span=9,adjust=False).mean()
    prev=c.shift(1); tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1)
    d["atr"]=tr.ewm(alpha=1/14,adjust=False).mean()
    nh=pd.concat([h.shift(2),h.shift(1),h.shift(-1),h.shift(-2)],axis=1)
    nl=pd.concat([l.shift(2),l.shift(1),l.shift(-1),l.shift(-2)],axis=1)
    d["fh"]=(h>nh.max(axis=1))&nh.notna().all(axis=1)
    d["fl"]=(l<nl.min(axis=1))&nl.notna().all(axis=1)
    return add_v21(d)

def simulate(d,i,p,spread):
    side,entry,sl,tp=p["side"],p["entry"],p["sl"],p["tp1"]
    risk=abs(entry-sl); cost=spread/risk; n=len(d); sg=1 if side=="BUY" else -1; fill=None
    for j in range(i+1,min(i+1+BT_FILL,n)):
        hi,lo=d.high.iat[j],d.low.iat[j]
        if (lo<=entry if sg==1 else hi>=entry): fill=j; break
        if (hi>=tp if sg==1 else lo<=tp): return None
    if fill is None: return None
    for j in range(fill,min(fill+BT_HOLD,n)):
        hi,lo=d.high.iat[j],d.low.iat[j]
        if (lo<=sl if sg==1 else hi>=sl): return dict(end=j,epoch=int(d.epoch.iat[fill]),side=side,R=-1-cost,result="LOSS")
        if j>fill and (hi>=tp if sg==1 else lo<=tp): return dict(end=j,epoch=int(d.epoch.iat[fill]),side=side,R=MIN_RR-cost,result="WIN")
    j=min(fill+BT_HOLD,n)-1
    return dict(end=j,epoch=int(d.epoch.iat[fill]),side=side,R=sg*(d.close.iat[j]-entry)/risk-cost,result="TIMEOUT")

def run_bt(d,spread,random_side=False,seed=7,progress=None,v21=False):
    rng=np.random.default_rng(seed); trades=[]; i=120; total=len(d)-122; cols=d.columns.get_indexer(["fh","fl"])
    while i<len(d)-2:
        if progress and i%500==0: progress(min((i-120)/max(total,1),1.0))
        w=d.iloc[i-119:i+1].copy(); w.iloc[-2:,cols]=False  # fractais das 2 últimas velas ainda não confirmados
        try: p=plan(w,force_side=(str(rng.choice(["BUY","SELL"])) if random_side else None),v21=v21)
        except RuntimeError: i+=1; continue
        if p["state"].startswith("ZONA PENDENTE"):
            t=simulate(d,i,p,spread)
            if t: trades.append(t); i=t["end"]+1; continue
        i+=1
    return pd.DataFrame(trades)

def wilson(w,n,z=1.96):
    if n==0: return 0.0,0.0
    p=w/n; den=1+z*z/n; c=p+z*z/(2*n); m=z*np.sqrt(p*(1-p)/n+z*z/(4*n*n))
    return float((c-m)/den),float((c+m)/den)

def stats_bt(t):
    if t.empty: return dict(n=0,win=0.0,lo=0.0,hi=0.0,exp=0.0,se=0.0,pf=0.0,tot=0.0,dd=0.0,streak=0)
    n=len(t); w=int((t.R>0).sum()); gp=float(t.R[t.R>0].sum()); gl=float(-t.R[t.R<0].sum())
    eq=t.R.cumsum(); dd=float((eq.cummax()-eq).max()); s=cur=0
    for r in t.R:
        cur=cur+1 if r<0 else 0; s=max(s,cur)
    lo,hi=wilson(w,n)
    return dict(n=n,win=w/n,lo=lo,hi=hi,exp=float(t.R.mean()),se=float(t.R.std(ddof=1)/np.sqrt(n)) if n>1 else 0.0,pf=(gp/gl if gl else 99.0),tot=float(t.R.sum()),dd=dd,streak=s)

def halves_ok(t):
    if len(t)<20: return False
    h=len(t)//2; return bool(t.R.iloc[:h].mean()>0 and t.R.iloc[h:].mean()>0)

def verdict(sr,sb,half_ok=True):
    if sr["n"]<100: return "wait","AMOSTRA INSUFICIENTE (menos de 100 operações)"
    if sr["exp"]<=0: return "sell","SEM VANTAGEM após custos"
    if sr["exp"]-2.58*sr["se"]<=0: return "wait","VANTAGEM NÃO COMPROVADA (dentro do ruído estatístico)"
    if sr["exp"]<=sb["exp"]: return "wait","NÃO BATE O CONTROLO ALEATÓRIO"
    if not half_ok: return "wait","NÃO SE MANTÉM NAS DUAS METADES DO PERÍODO"
    return "buy","INDÍCIO DE VANTAGEM — validar em demo e noutro período"

# ---------------- relatório no novo formato ----------------
def build_report(p,d,visual):
    last=d.iloc[-1]; rec=d.iloc[-100:]
    sup=[float(x) for x in rec.loc[rec.fl,"low"].tail(8) if float(x)<p["price"]]
    res=[float(x) for x in rec.loc[rec.fh,"high"].tail(8) if float(x)>p["price"]]
    sup=max(sup) if sup else None; res=min(res) if res else None
    trend=("alta (EMA20 acima da EMA50)" if p["ema20"]>p["ema50"] else "baixa (EMA20 abaixo da EMA50)")
    pa="compradora" if last.close>last.open else "vendedora" if last.close<last.open else "neutra"
    macd="acima" if p["macd"]>p["macds"] else "abaixo"
    parts=[f"<p><b>Tendência:</b> {trend}; último fecho {f(p['price'])}.</p>",
           f"<p><b>Price Action:</b> última vela fechada {pa}.</p>",
           f"<p><b>Suportes/resistências (fractais):</b> suporte {f(sup)} · resistência {f(res)}.</p>",
           f"<p><b>Indicadores:</b> RSI {p['rsi']:.1f}; MACD {macd} do sinal; ATR {f(p['atr'])}.</p>",
           f"<p><b>Pontuação:</b> BUY {p['buy']} · SELL {p['sell']} (força técnica, não probabilidade).</p>"]
    if p["entry"] is None:
        parts.append("<p><b>Plano:</b> sem entrada operacional. Aguardar nova configuração.</p>")
    else:
        parts.append(f"<p><b>Estado:</b> {escape(p['state'])}</p>")
        parts.append(f'<div class="lv"><b>Zona de entrada</b><span class="e">{f(p["lo"])} – {f(p["hi"])}</span></div>'
                     f'<div class="lv"><b>Stop Loss</b><span class="s">{f(p["sl"])}</span></div>'
                     f'<div class="lv"><b>Take Profit 1</b><span class="t">{f(p["tp1"])}</span></div>'
                     f'<div class="lv"><b>Take Profit 2</b><span class="t">{f(p["tp2"]) if p["tp2"] is not None else "Não projectado"}</span></div>'
                     f'<div class="lv"><b>Risco/retorno (TP1)</b><span>1:{p["rr1"]:.2f}</span></div>')
        parts.append(f"<p style='margin-top:10px'><b>Activação:</b> {escape(p['trigger'])}</p><p><b>Invalidação:</b> {escape(p['invalid'])}</p>")
        if p["obstacle"] is not None: parts.append(f"<p>⚠️ Obstáculo estrutural antes do TP1: {f(p['obstacle'])}.</p>")
    if visual: parts.append(f"<p><b>Comentário visual (não altera os níveis):</b> {escape(visual)}</p>")
    return "".join(parts),sup,res

# ---------------- interface ----------------
res_state=st.session_state.get("v19")
on=bool(res_state)
st.markdown(f'<h1 class="brand">DONCULLER<span>-</span>TRADER47</h1><div class="pill {"on" if on else ""}">{"Dados Deriv ligados" if on else "A aguardar análise"}</div><hr class="sep">'
            '<h2 class="hero">Analisa o gráfico antes de decidir.</h2>'
            '<p class="lead">Os níveis são calculados a partir das velas fechadas da Deriv. O screenshot serve para conferência visual.</p>',unsafe_allow_html=True)

try: rows=symbols()
except Exception as e: st.error(f"Não foi possível obter os instrumentos Deriv: {e}"); st.stop()

def in_market(x,m):
    sym=str(x.get("underlying_symbol") or x.get("symbol") or ""); cat=category(x)
    if m=="Índices Sintéticos": return cat=="Índices sintéticos"
    return cat in ("Forex","Commodities e metais") or sym.startswith("frx")

with st.container(border=True):
    st.markdown('<h3 class="step">01 · Preparar análise</h3>',unsafe_allow_html=True)
    mercado=st.selectbox("Mercado",["Índices Sintéticos","Forex"])
    items=sorted([x for x in rows if in_market(x,mercado)],key=label)
    names={label(x):x for x in items}
    chosen=st.selectbox("Ativo",list(names),index=None,placeholder="Selecionar ativo…",key=f"ativo_{mercado}")
    c1,c2=st.columns(2)
    tf=c1.selectbox("Timeframe",list(TF),index=2)
    platform=c2.selectbox("Plataforma",["Deriv MT5","MT5 de outro broker","cTrader","TradingView","Outra"])
    upload=st.file_uploader("Screenshot (opcional)",type=["png","jpg","jpeg","webp"],key="v19_upload")
    img=None
    if upload:
        try: img=Image.open(upload); img.load()
        except (UnidentifiedImageError,OSError): st.error("Imagem inválida.")
    usev21=st.checkbox("Usar filtros V21 (experimental)",value=False)
    run=st.button("Analisar gráfico")
    st.markdown('<div class="warn">Não arrisques dinheiro real apenas com um sinal automático. O sistema não garante resultados. Testa primeiro em Demo.</div>',unsafe_allow_html=True)

if run:
    if not chosen: st.warning("Seleciona primeiro o ativo.")
    else:
        item=names[chosen]; sym=item.get("underlying_symbol") or item.get("symbol")
        try:
            with st.spinner("A obter velas fechadas e a validar os níveis..."):
                d,age=candles(sym,TF[tf]); d=indicators(d); p=plan(d,v21=usev21)
                visual=comment_image(img,{"platform":platform,"display":chosen,"tf":tf},MODEL) if img is not None else None
                body,sup,res=build_report(p,d,visual)
                st.session_state["v19"]=dict(p=p,body=body,sup=sup,res=res,age=age,epoch=int(d.epoch.iloc[-1]),sym=sym,tf=tf,visual=visual)
                res_state=st.session_state["v19"]
        except Exception as e:
            st.session_state.pop("v19",None); res_state=None; st.error(str(e))

with st.container(border=True):
    st.markdown('<h3 class="step">02 · Relatório da IA</h3>',unsafe_allow_html=True)
    if not res_state:
        st.markdown('<span class="badge">À ESPERA DA ANÁLISE</span><div class="report">Seleciona o ativo e o timeframe e toca em Analisar gráfico. O relatório explica a tendência, Price Action, suportes/resistências, indicadores, decisão BUY/SELL/AGUARDAR e níveis.</div>',unsafe_allow_html=True)
        chips=[("Tendência e estrutura",None),("Price Action e velas",None),("Suportes e resistências",None),("Indicadores visíveis",None),("Risco/retorno",None),("Dados atuais (pendente)",None)]
    else:
        p=res_state["p"]; cls={"BUY":"buy","SELL":"sell","AGUARDAR":"wait"}[p["side"]]
        st.markdown(f'<span class="badge {cls}">DECISÃO: {p["side"]}</span><div class="report">{res_state["body"]}</div>',unsafe_allow_html=True)
        ev=p["br"] if p["side"]=="BUY" else p["sr"] if p["side"]=="SELL" else []
        has=lambda k:any(k in x for x in ev)
        plan_ok=p["entry"] is not None and p["plan_quality"] in ("Plano técnico disponível","Plano com obstáculo intermédio")
        chips=[("Tendência e estrutura",has("EMA")),("Price Action e velas",has("vela")),
               ("Suportes e resistências",res_state["sup"] is not None or res_state["res"] is not None),
               ("Indicadores",has("MACD") and has("RSI")),("Risco/retorno",plan_ok),("Dados atuais",True)]
    html='<div class="chips">'+"".join(f'<div class="chip"><span class="{"ok" if s else "no"}">{"✓" if s else "–"}</span> {escape(n)}</div>' if s is not None else f'<div class="chip"><span class="no">–</span> {escape(n)}</div>' for n,s in chips)+"</div>"
    st.markdown("<b>Confirmações a avaliar</b>"+html,unsafe_allow_html=True)
    if res_state:
        st.caption(f"Fonte: Deriv OHLC ({res_state['sym']}) · {res_state['tf']} · última vela fechada {datetime.fromtimestamp(res_state['epoch'],timezone.utc):%Y-%m-%d %H:%M UTC} · idade {int(res_state['age'])} s.")

with st.container(border=True):
    st.markdown('<h3 class="step">03 · Backtest do motor</h3>',unsafe_allow_html=True)
    st.caption("Usa o ativo e o timeframe escolhidos no cartão 01. Compara a V20, a V21 (com filtros) e direção aleatória.")
    b1,b2=st.columns(2)
    ncand=b1.selectbox("Velas",[5000,10000,20000],index=1)
    spread=b2.number_input("Spread (unid. de preço)",min_value=0.0,value=(0.40 if (chosen and "XAU" in chosen.upper()) else 0.0),step=0.05,format="%.4f",key=f"sp_{chosen}")
    run_bt_btn=st.button("Executar backtest")
    if run_bt_btn:
        if not chosen: st.warning("Seleciona primeiro o ativo.")
        else:
            sym_bt=names[chosen].get("underlying_symbol") or names[chosen].get("symbol")
            try:
                bar=st.progress(0.0,text="A descarregar histórico...")
                raw=fetch_hist(sym_bt,TF[tf],ncand); dd_=indicators_fast(raw)
                bar.progress(0.0,text="A simular o motor...")
                tr=run_bt(dd_,spread,False,progress=lambda x:bar.progress(x/3,text="A simular o motor V20..."))
                t21=run_bt(dd_,spread,False,v21=True,progress=lambda x:bar.progress(1/3+x/3,text="A simular o motor V21..."))
                tb=run_bt(dd_,spread,True,v21=True,progress=lambda x:bar.progress(2/3+x/3,text="A simular o controlo aleatório..."))
                bar.empty()
                st.session_state["bt"]=dict(tr=tr,t21=t21,tb=tb,sym=sym_bt,tf=tf,n=len(raw),spread=spread,
                                            t0=int(raw.epoch.iloc[0]),t1=int(raw.epoch.iloc[-1]))
            except Exception as e:
                st.session_state.pop("bt",None); st.error(str(e))
    bt=st.session_state.get("bt")
    if bt:
        s20,sr,sb=stats_bt(bt["tr"]),stats_bt(bt["t21"]),stats_bt(bt["tb"]); k,msg=verdict(sr,sb,halves_ok(bt["t21"]))
        st.markdown(f'<span class="badge {k}">{msg}</span>',unsafe_allow_html=True)
        fm=lambda s:[f'{s["n"]}',f'{s["win"]:.1%}',f'{s["lo"]:.0%}–{s["hi"]:.0%}',f'{s["exp"]:+.3f} R',f'{s["pf"]:.2f}',f'{s["tot"]:+.1f} R',f'{s["dd"]:.1f} R',f'{s["streak"]}']
        tbl=pd.DataFrame({"V20":fm(s20),"V21":fm(sr),"Aleatório":fm(sb)},index=["Operações","Win rate","IC 95%","Expectância/op.","Profit factor","Total","Drawdown máx.","Máx. losses seguidos"])
        st.dataframe(tbl,use_container_width=True)
        t21=bt["t21"]
        if len(t21)>=2:
            hh=len(t21)//2; st.caption(f'V21 por metades do período: 1ª {t21.R.iloc[:hh].mean():+.3f} R ({hh} op.) · 2ª {t21.R.iloc[hh:].mean():+.3f} R ({len(t21)-hh} op.). O veredicto refere-se à V21 contra o aleatório.')
        a0=datetime.fromtimestamp(bt["t0"],timezone.utc); a1=datetime.fromtimestamp(bt["t1"],timezone.utc)
        st.caption(f'{bt["sym"]} · {bt["tf"]} · {bt["n"]} velas ({a0:%Y-%m-%d} a {a1:%Y-%m-%d} UTC) · spread {bt["spread"]}. Só há vantagem se a expectância do Motor for claramente positiva, melhor que o Aleatório e com 100+ operações.')
        if not bt["t21"].empty:
            h=bt["t21"].copy(); h["Hora UTC"]=pd.to_datetime(h.epoch,unit="s").dt.hour
            g=h.groupby("Hora UTC").R.agg(["count","mean"]).round(3); g.columns=["Operações","Expectância R"]
            st.markdown("<b>Por hora UTC</b> (mín. 5 operações)",unsafe_allow_html=True)
            st.dataframe(g[g["Operações"]>=5],use_container_width=True)
            st.download_button("Descarregar operações (CSV)",bt["t21"].to_csv(index=False),file_name=f'backtest_{bt["sym"]}_{bt["tf"]}.csv')

st.markdown('<div class="foot">A análise usa velas reais da Deriv; o screenshot só serve para comentário visual. Nenhuma taxa de acerto é garantida; valida o sistema com backtest antes de usar dinheiro real.</div>',unsafe_allow_html=True)
