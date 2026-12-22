import os, json, time, re, base64
from io import BytesIO
from datetime import datetime, timezone
from html import escape
import requests, numpy as np, pandas as pd, streamlit as st, websocket
from PIL import Image, ImageOps, UnidentifiedImageError

APP="DONCULLER-TRADE47"; VERSION="V18.1 PRECISÃO"
WS=os.getenv("DERIV_WS_URL","wss://api.derivws.com/trading/v1/options/ws/public")
OR_URL="https://openrouter.ai/api/v1/chat/completions"
MODEL=os.getenv("OPENROUTER_MODEL","nvidia/nemotron-3.5-super-vl:free").strip()
TF={"M1":60,"M5":300,"M15":900,"M30":1800,"H1":3600,"H4":14400,"D1":86400}
MIN_RR=1.5                      # RR base (a IA calibra o melhor RR por activo/timeframe)
RR_GRID=(1.0,1.25,1.5,2.0)      # RR testados internamente
ADX_MIN=20                      # força de tendência mínima para pontuar
SB_GRID=(0.25,0.5,0.8,1.2); SB_DEF=0.5   # folga do SL além do swing (em ATR), calibrada por activo
MAX_RISK_ATR=3.0                # SL nunca mais longe do que isto (em ATR)
HTF_K={60:5,300:3,900:4,1800:2,3600:4,14400:6,86400:5}  # timeframe superior = base x K
MAX_WAIT=6; MAX_HOLD=40; COST_R=0.05; MIN_TRADES=15     # parâmetros do teste interno

st.set_page_config(page_title=APP,page_icon="🦁",layout="wide")
st.markdown("""<style>
.stApp{background:#070b1b;color:#f4f6fb}
section[data-testid="stSidebar"]{background:#0b1b2d}
.hero{background:linear-gradient(110deg,#080b20,#10102d 55%,#080b20);border:1px solid #6d28d9;border-radius:18px;padding:22px 18px;text-align:center;box-shadow:0 0 24px #7c3aed55;margin-bottom:18px}
.brand{font-size:clamp(30px,5vw,48px);font-weight:900;color:#fff;text-shadow:3px 4px 0 #050505,0 0 14px #8b5cf6;letter-spacing:.5px;margin:0}
.tagline{font-size:14px;font-weight:800;color:#fff;text-shadow:2px 2px 2px #000;letter-spacing:1.4px;margin-top:3px}
.ai-accent{color:#c084fc}
.result-card{background:linear-gradient(145deg,#0a1329,#11102c);border:1px solid #8b5cf6;border-radius:16px;padding:18px;min-height:340px;box-shadow:0 0 18px #7c3aed33}
.card-title{font-size:19px;font-weight:900;color:#fff;text-shadow:2px 2px 2px #000;text-align:center;border-bottom:1px solid #55418a;padding-bottom:12px;margin-bottom:14px;letter-spacing:.5px}
.signal-row{display:flex;align-items:center;justify-content:space-between;padding:12px 10px;border:1px solid #303a61;border-radius:11px;margin:9px 0;background:#080f22;font-size:20px;font-weight:900}
.signal-buy{color:#25d887}.signal-sell{color:#ff6874}.signal-wait{color:#ffc857}
.final-signal{margin-top:14px;border:1px solid #8b5cf6;border-radius:12px;background:linear-gradient(100deg,#24105b,#11152e);padding:13px;text-align:center;font-size:25px;font-weight:950;color:#fff;text-shadow:2px 2px 2px #000}
.final-buy{color:#25d887}.final-sell{color:#ff6874}.final-wait{color:#ffc857}
.plan-status{background:#21154a;border:1px solid #8b5cf6;border-radius:10px;padding:10px;text-align:center;color:#e9d5ff;font-weight:800;margin-bottom:13px}
.level{display:flex;justify-content:space-between;gap:12px;padding:11px 4px;border-bottom:1px solid #293451;font-size:16px}
.level b{color:#fff}.level span{font-weight:800;text-align:right;overflow-wrap:anywhere}
.entry-value{color:#67e8f9}.sl-value{color:#ff6874}.tp-value{color:#25d887}
.zone{background:#17133a;border:1px solid #6d28d9;border-radius:10px;padding:12px;margin-top:13px;color:#eee;text-align:center;font-weight:750}
.small{color:#9fb3c8;font-size:13px}
div.stButton>button{background:#6d28d9;color:white;border:1px solid #a78bfa;font-weight:800;min-height:46px}
div.stButton>button:hover{background:#7c3aed;color:white;border-color:#c4b5fd}
</style>""",unsafe_allow_html=True)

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

def candles(symbol,gran,count=1500):
    msg=deriv({"ticks_history":symbol,"adjust_start_time":1,"count":count,"end":"latest","start":1,"style":"candles","granularity":gran,"req_id":12},timeout=30)
    rows=msg.get("candles")
    if not isinstance(rows,list) or len(rows)<100: raise RuntimeError("Velas insuficientes.")
    d=pd.DataFrame(rows)
    for c in ("open","high","low","close","epoch"): d[c]=pd.to_numeric(d[c],errors="coerce")
    d=d.dropna().sort_values("epoch").drop_duplicates("epoch").reset_index(drop=True)
    d["epoch"]=d.epoch.astype("int64")
    ok=(d.high>=d[["open","close","low"]].max(axis=1))&(d.low<=d[["open","close","high"]].min(axis=1))&(d.high>=d.low)
    d=d[ok].reset_index(drop=True)
    if len(d)<100: raise RuntimeError("Velas OHLC inválidas.")
    d=d.iloc[:-1].copy().reset_index(drop=True) # última vela pode estar aberta
    age=time.time()-float(d.epoch.iloc[-1])
    if age>max(gran*2.5,900): raise RuntimeError("Dados demasiado antigos; análise cancelada.")
    return d,age

def _gran(d):
    g=float(d.epoch.diff().median())
    return min(HTF_K,key=lambda k:abs(k-g))

def _htf(d,gran):
    """Tendência do timeframe superior (reamostrado das mesmas velas), só com velas HTF já fechadas."""
    step=gran*HTF_K[gran]
    g=d.groupby((d.epoch//step*step).values)
    h=pd.DataFrame({"close":g.close.last()}); h.index.name="start"; h=h.reset_index()
    c=h.close; e20=c.ewm(span=20,adjust=False).mean(); e50=c.ewm(span=50,adjust=False).mean()
    h["trend"]=np.where((e20>e50)&(c>e50),1,np.where((e20<e50)&(c<e50),-1,0))
    h["end"]=(h.start+step).astype("int64")
    left=pd.DataFrame({"t":(d.epoch+gran).astype("int64")})
    m=pd.merge_asof(left,h[["end","trend"]],left_on="t",right_on="end",direction="backward")
    return m.trend.fillna(0).astype(int).values

def indicators(d):
    d=d.copy(); c,h,l=d.close,d.high,d.low
    d["ema20"]=c.ewm(span=20,adjust=False).mean(); d["ema50"]=c.ewm(span=50,adjust=False).mean()
    delta=c.diff(); g=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
    loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
    d["rsi"]=(100-100/(1+g/loss.replace(0,np.nan))).fillna(50)
    d["macd"]=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
    d["macds"]=d.macd.ewm(span=9,adjust=False).mean()
    prev=c.shift(1); tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1)
    trc=tr.clip(upper=2.5*tr.rolling(50,min_periods=10).median().bfill())   # ignora picos/saltos
    d["atr"]=trc.ewm(alpha=1/14,adjust=False).mean()
    # fractais (vectorizado; as 2 últimas velas nunca são fractais)
    d["fh"]=(h>h.shift(1))&(h>h.shift(2))&(h>h.shift(-1))&(h>h.shift(-2))
    d["fl"]=(l<l.shift(1))&(l<l.shift(2))&(l<l.shift(-1))&(l<l.shift(-2))
    # ADX / DI: tendência vs mercado lateral
    up=h.diff(); dn=-l.diff()
    pdm=pd.Series(np.where((up>dn)&(up>0),up,0.0),index=d.index); mdm=pd.Series(np.where((dn>up)&(dn>0),dn,0.0),index=d.index)
    atr=d.atr.replace(0,np.nan)
    d["pdi"]=(100*pdm.ewm(alpha=1/14,adjust=False).mean()/atr).fillna(0)
    d["mdi"]=(100*mdm.ewm(alpha=1/14,adjust=False).mean()/atr).fillna(0)
    dx=100*(d.pdi-d.mdi).abs()/(d.pdi+d.mdi).replace(0,np.nan)
    d["adx"]=dx.ewm(alpha=1/14,adjust=False).mean().fillna(0)
    d["htf"]=_htf(d,_gran(d))
    return d

def plan(d,rr=None,_cal=True,sb=None):
    """Motor direccional V17 + confirmação de tendência (timeframe superior, ADX/DI, inclinação EMA50).
    SL no swing mais próximo; TP1 respeita obstáculos; RR calibrado por backtest interno."""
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
    # reforço de precisão: operar a favor da tendência maior
    if int(a.htf)==1: buy+=2; br.append("timeframe superior em alta")
    elif int(a.htf)==-1: sell+=2; sr.append("timeframe superior em baixa")
    if a.adx>=ADX_MIN:
        if a.pdi>a.mdi: buy+=1; br.append(f"ADX {a.adx:.0f} com +DI dominante")
        elif a.mdi>a.pdi: sell+=1; sr.append(f"ADX {a.adx:.0f} com -DI dominante")
    slope=float(a.ema50-d.ema50.iloc[-6])
    if slope>0: buy+=1; br.append("EMA50 inclinada para cima")
    elif slope<0: sell+=1; sr.append("EMA50 inclinada para baixo")
    side="BUY" if buy>=4 and buy-sell>=2 else "SELL" if sell>=4 and sell-buy>=2 else "AGUARDAR"
    out=dict(side=side,ok=False,bt=None,rr_used=None,buy=buy,sell=sell,price=price,atr=atr,rsi=float(a.rsi),ema20=float(a.ema20),ema50=float(a.ema50),
             macd=float(a.macd),macds=float(a.macds),adx=float(a.adx),htf=int(a.htf),br=br,sr=sr,lo=None,hi=None,entry=None,sl=None,tp=None,tp1=None,tp2=None,
             rr=None,rr1=None,rr2=None,obstacle=None,state="Sem operação validada",trigger="—",invalid="—",plan_quality="Sem plano")
    if side=="AGUARDAR": return out
    if rr is None or sb is None: rr,sb,out["bt"]=_calibrate(d,(int(d.epoch.iloc[-1]),len(d))) if _cal else (MIN_RR,SB_DEF,None)
    out["rr_used"]=rr; out["sb"]=sb
    recent=d.iloc[-100:]
    fhm=recent.fh.copy(); flm=recent.fl.copy(); fhm.iloc[-2:]=False; flm.iloc[-2:]=False   # sem olhar para o futuro
    lows=recent.low[flm].tail(8); highs=recent.high[fhm].tail(8)
    half=max(.12*atr,abs(price)*.00002)
    if side=="BUY":
        anchor=min(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        near=[float(x) for x in lows if float(x)<lo]               # fundo estrutural mais próximo
        swinglo=max(near) if near else float(recent.low.tail(20).min())
        sl=min(swinglo-sb*atr,lo-(sb+.3)*atr); entry=(lo+hi)/2
        sl=max(sl,entry-MAX_RISK_ATR*atr); risk=entry-sl
        hv=sorted(float(x) for x in highs)
        tp1=entry+rr*risk
        obstacle=next((x for x in hv if entry<x<tp1),None)
        if obstacle is not None and (obstacle-entry)>=risk:         # TP1 antes do obstáculo: acerta mais vezes
            tp1=obstacle-.1*atr; obstacle=None
        tp2=next((x for x in hv if x>tp1+.2*atr),None)
        rr1=(tp1-entry)/risk if risk>0 else None
        rr2=(tp2-entry)/risk if tp2 is not None and risk>0 else None
        trigger=f"Esperar recuo à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente comprador."
        invalid=f"Fecho abaixo de {sl:.5f} ou quebra do fundo estrutural."
        valid=sl<lo<hi<tp1
    else:
        anchor=max(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        near=[float(x) for x in highs if float(x)>hi]              # topo estrutural mais próximo
        swinghi=min(near) if near else float(recent.high.tail(20).max())
        sl=max(swinghi+sb*atr,hi+(sb+.3)*atr); entry=(lo+hi)/2
        sl=min(sl,entry+MAX_RISK_ATR*atr); risk=sl-entry
        lv=sorted((float(x) for x in lows),reverse=True)
        tp1=entry-rr*risk
        obstacle=next((x for x in lv if tp1<x<entry),None)
        if obstacle is not None and (entry-obstacle)>=risk:
            tp1=obstacle+.1*atr; obstacle=None
        tp2=next((x for x in lv if x<tp1-.2*atr),None)
        rr1=(entry-tp1)/risk if risk>0 else None
        rr2=(entry-tp2)/risk if tp2 is not None and risk>0 else None
        trigger=f"Esperar subida à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente vendedora."
        invalid=f"Fecho acima de {sl:.5f} ou quebra do topo estrutural."
        valid=tp1<lo<hi<sl
    if min(abs(price-lo),abs(price-hi))>1.25*atr:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
                   state="CENÁRIO EXPIRADO — não entrar; actualizar análise",trigger="Preço afastado da zona planeada. Esperar nova configuração.",
                   invalid=invalid,plan_quality="Expirado")
        return out
    if not valid or not np.isfinite([entry,sl,tp1,rr1]).all() or risk<=0:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
                   state="Direcção identificada; plano sem níveis válidos",trigger=trigger,invalid=invalid,plan_quality="Rever níveis")
        return out
    quality="Plano com obstáculo intermédio" if obstacle is not None else "Plano técnico disponível"
    out.update(ok=True,lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,
               state="ZONA PENDENTE — aguardar activação",trigger=trigger,invalid=invalid,plan_quality=quality)
    return out

def _bt(d,rr,sb,start):
    """Teste interno: repete o motor vela a vela, só com dados disponíveis em cada momento.
    Ordem limite na zona; SL primeiro se SL e TP na mesma vela; custo fixo por operação."""
    H,L,C=d.high.values,d.low.values,d.close.values; n=len(d); R=[]; i=start
    while i<n-2:
        try: p=plan(d.iloc[:i+1],rr,False,sb)
        except RuntimeError: i+=1; continue
        if not p["ok"]: i+=1; continue
        buy=p["side"]=="BUY"; e,sl,tp=p["entry"],p["sl"],p["tp1"]; risk=abs(e-sl)
        fill=next((j for j in range(i+1,min(i+1+MAX_WAIT,n)) if (L[j]<=e if buy else H[j]>=e)),None)
        if fill is None: i+=1; continue
        r=None; end=min(fill+MAX_HOLD,n); k=fill
        for k in range(fill,end):
            if (L[k]<=sl if buy else H[k]>=sl): r=-1.0; break
            if k>fill and (H[k]>=tp if buy else L[k]<=tp): r=abs(tp-e)/risk; break
        if r is None:
            k=end-1; r=((C[k]-e) if buy else (e-C[k]))/risk
        R.append(r-COST_R); i=k+1
    if not R: return dict(n=0,wr=0.0,exp=0.0)
    a=np.array(R); return dict(n=int(len(a)),wr=float((a>0).mean()*100),exp=float(a.mean()))

@st.cache_data(ttl=1800,show_spinner=False)
def _calibrate(_d,key):
    """Calibra, para este activo/timeframe, a folga do SL (comportamento dos pavios) e o RR do TP1."""
    start=max(150,60*HTF_K[_gran(_d)])
    if len(_d)<start+60: return MIN_RR,SB_DEF,None
    rs={x:_bt(_d,MIN_RR,x,start) for x in SB_GRID}
    vs=[x for x in SB_GRID if rs[x]["n"]>=MIN_TRADES]
    sb=max(vs,key=lambda x:rs[x]["exp"]) if vs else SB_DEF
    res={r:(rs[sb] if (r==MIN_RR and sb in rs) else _bt(_d,r,sb,start)) for r in RR_GRID}
    valid=[r for r in RR_GRID if res[r]["n"]>=MIN_TRADES]
    rr=max(valid,key=lambda r:res[r]["exp"]) if valid else MIN_RR
    return rr,sb,dict(res[rr])

def comment_image(img,meta,p,model):
    key=os.getenv("OPENROUTER_API_KEY","").strip()
    if not key: return "Comentário visual indisponível: falta OPENROUTER_API_KEY."
    im=ImageOps.exif_transpose(img).convert("RGB"); im.thumbnail((1300,1300))
    b=BytesIO(); im.save(b,"JPEG",quality=82)
    prompt=(f"Comenta em português, até 4 frases, apenas o que vês no screenshot. Plataforma {meta['platform']}, activo Deriv {meta['display']}, timeframe {meta['tf']}. "
            f"Não alteres o sinal nem os níveis calculados a partir de OHLC. Não inventes dados.")
    payload={"model":model,"temperature":.1,"max_tokens":300,"messages":[{"role":"user","content":[{"type":"text","text":prompt},{"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(b.getvalue()).decode()}}]}]}
    try:
        r=requests.post(OR_URL,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json","HTTP-Referer":"https://doncullertrade47.onrender.com","X-Title":APP},json=payload,timeout=(20,90))
        r.raise_for_status(); c=r.json()["choices"][0]["message"]["content"]
        return " ".join(x.get("text","") for x in c if isinstance(x,dict)) if isinstance(c,list) else str(c)
    except Exception: return "Comentário visual indisponível; os níveis técnicos não foram alterados."

def f(x): return "—" if x is None else f"{x:.5f}".rstrip("0").rstrip(".")

st.markdown(f'<div class="hero"><h1 class="brand">🦁 DonCullerTrade47</h1><div class="tagline">IA Trading Chart Analyzer</div><div class="small ai-accent">{VERSION} · ANÁLISE TÉCNICA</div></div>',unsafe_allow_html=True)
try:
    with st.sidebar:
        st.subheader("Configuração")
        if st.button("🔄 Actualizar instrumentos"): symbols.clear()
        rows=symbols(); groups={}
        for x in rows: groups.setdefault(category(x),[]).append(x)
        order=["Índices sintéticos","Forex","Cripto","Commodities e metais","Índices e acções","Outros"]
        cats=[x for x in order if groups.get(x)]
        cat=st.selectbox("Mercado",cats)
        opts=sorted(groups[cat],key=label)
        chosen=st.selectbox("Instrumento",[label(x) for x in opts])
        item=next(x for x in opts if label(x)==chosen)
        platform=st.selectbox("Plataforma do gráfico",["Deriv MT5","MT5 de outro broker","cTrader","TradingView","Outra"])
        tf=st.selectbox("Timeframe",list(TF),index=1)
        model=st.text_input("Modelo OpenRouter",MODEL)
        st.caption("A lista inclui todos os instrumentos devolvidos pela Deriv; não inventa pares ou símbolos indisponíveis.")
except Exception as e:
    st.error(f"Não foi possível obter os instrumentos Deriv: {e}"); st.stop()

st.subheader("Gráfico para análise")
upload=st.file_uploader("Carrega o screenshot do gráfico",type=["png","jpg","jpeg","webp"],key="v17_upload")
img=None
if upload:
    try:
        img=Image.open(upload); img.load()
        with st.expander("Pré-visualizar screenshot",expanded=False): st.image(img,caption="Imagem recebida",use_container_width=True)
    except (UnidentifiedImageError,OSError): st.error("Imagem inválida.")
st.warning("O activo e timeframe escolhidos têm de corresponder exactamente ao screenshot. Activos de outro broker podem ter preços diferentes.")
run=st.button("🦁 ANALISAR GRÁFICO",use_container_width=True)
if run:
    if img is None: st.warning("Carrega primeiro o screenshot.")
    else:
        try:
            sym=item.get("underlying_symbol") or item.get("symbol")
            with st.spinner("A obter velas fechadas, a calibrar e a validar os níveis (alguns segundos)..."):
                d,age=candles(sym,TF[tf]); d=indicators(d); p=plan(d)
                meta={"platform":platform,"display":chosen,"tf":tf}
                visual=comment_image(img,meta,p,model.strip())
                st.session_state["v17"]={"p":p,"age":age,"epoch":int(d.epoch.iloc[-1]),"sym":sym,"meta":meta,"visual":visual}
        except Exception as e:
            st.session_state.pop("v17",None); st.error(str(e))

result=st.session_state.get("v17")
if result:
    p=result["p"]
    final_class={"BUY":"final-buy","SELL":"final-sell","AGUARDAR":"final-wait"}[p["side"]]
    buy_line=f'<div class="signal-row"><span class="signal-buy">▲ BUY</span><span class="signal-buy">{p["buy"]} pontos</span></div>'
    sell_line=f'<div class="signal-row"><span class="signal-sell">▼ SELL</span><span class="signal-sell">{p["sell"]} pontos</span></div>'
    wait_line='<div class="signal-row"><span class="signal-wait">Ⅱ AGUARDAR</span><span class="signal-wait">Sem direcção validada</span></div>'
    if p["entry"] is None:
        levels='<div class="plan-status">SEM ENTRADA OPERACIONAL</div><p>Não existem níveis válidos para apresentar neste momento.</p>'
    else:
        entry_status="EXPIRADO — não entrar" if p["plan_quality"]=="Expirado" else ("PENDENTE — aguardar activação" if "PENDENTE" in p["state"] else p["plan_quality"])
        levels=f'''<div class="plan-status">{escape(entry_status)}</div>
        <div class="level"><b>Entrada de referência</b><span class="entry-value">{f(p['entry'])}</span></div>
        <div class="level"><b>Stop Loss (SL)</b><span class="sl-value">{f(p['sl'])}</span></div>
        <div class="level"><b>Take Profit 1 (TP1)</b><span class="tp-value">{f(p['tp1'])}</span></div>'''
        if p["tp2"] is not None: levels+=f'<div class="level"><b>Take Profit 2 (TP2)</b><span class="tp-value">{f(p["tp2"])}</span></div>'
        else: levels+='<div class="level"><b>Take Profit 2 (TP2)</b><span>Não projectado</span></div>'
        levels+=f'<div class="zone">ZONA DE ENTRADA<br>{f(p["lo"])} – {f(p["hi"])}</div>'
    left,right=st.columns(2,gap="medium")
    with left:
        st.markdown(f'''<div class="result-card"><div class="card-title">RESULTADO DAS ANÁLISES</div>
        {buy_line}{sell_line}{wait_line}
        <div class="final-signal">DECISÃO FINAL<br><span class="{final_class}">{p["side"]}</span></div>
        <p class="small" style="text-align:center;margin-top:12px">Força técnica: BUY {p["buy"]} · SELL {p["sell"]} — pontuação, não probabilidade.</p>
        </div>''',unsafe_allow_html=True)
    with right:
        st.markdown(f'''<div class="result-card"><div class="card-title">ENTRADA · STOP LOSS · TAKE PROFIT</div>
        {levels}</div>''',unsafe_allow_html=True)
    with st.expander("Detalhes técnicos da análise",expanded=False):
        st.write(f"**Activo:** {result['meta']['display']} · **Timeframe:** {result['meta']['tf']} · **Fonte:** Deriv OHLC ({result['sym']})")
        st.write(f"**Último fecho confirmado:** {f(p['price'])}")
        st.write(f"**RSI:** {p['rsi']:.1f} | **EMA20:** {f(p['ema20'])} | **EMA50:** {f(p['ema50'])}")
        st.write(f"**MACD:** {f(p['macd'])} | **Sinal:** {f(p['macds'])} | **ATR:** {f(p['atr'])}")
        st.write(f"**ADX:** {p['adx']:.1f} | **Tendência TF superior:** {({1:'alta',-1:'baixa',0:'neutra'})[p['htf']]}")
        st.write("**Evidências BUY:** "+("; ".join(p["br"]) or "Sem confirmação."))
        st.write("**Evidências SELL:** "+("; ".join(p["sr"]) or "Sem confirmação."))
        st.write("**Activação:** "+p["trigger"])
        st.write("**Invalidação:** "+p["invalid"])
        if p["bt"]: st.write(f"**Teste histórico interno (RR {p['rr_used']:.2f}, folga do SL {p['sb']:.2f} ATR):** {p['bt']['n']} operações · win rate {p['bt']['wr']:.0f}% · expectativa {p['bt']['exp']:+.2f} R. Passado não garante futuro.")
        if p["obstacle"] is not None: st.warning(f"Obstáculo estrutural antes do TP1: {f(p['obstacle'])}. Pode travar ou inverter o movimento.")
        else: st.write("**Obstáculo estrutural antes do TP1:** tratado no TP1 ou não detectado nos fractais recentes.")
        st.markdown("**Comentário visual**")
        st.write(result["visual"])
        st.caption(f"Última vela fechada: {datetime.fromtimestamp(result['epoch'],timezone.utc):%Y-%m-%d %H:%M UTC} · idade {int(result['age'])} s.")
else:
    st.info("Depois de escolher o activo e o timeframe na barra lateral e carregar o screenshot, toca em ANALISAR GRÁFICO.")

st.divider()
st.markdown('<div class="small">DonCullerTrade47 separa direcção do sinal e qualidade do plano. A direcção exige confirmação do timeframe superior, ADX/DI e inclinação da EMA50. O SL usa o swing mais próximo com uma folga calibrada para o comportamento dos pavios de cada activo (máx. 3 ATR), e o ATR ignora saltos e picos; o TP1 usa o RR que melhor resultou no histórico deste activo/timeframe e fica antes do primeiro obstáculo estrutural; TP2 depende de fractal estrutural válido. Não guarda histórico. A lista é dinâmica, mas limitada aos instrumentos que a Deriv disponibiliza nesta API. Nenhum método garante que o mercado alcance o alvo. Testar primeiro em Demo.</div>',unsafe_allow_html=True)
