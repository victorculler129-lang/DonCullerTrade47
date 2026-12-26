import os, json, time, base64
from io import BytesIO
from datetime import datetime, timezone
import requests, numpy as np, pandas as pd, streamlit as st, websocket
from PIL import Image, ImageOps, UnidentifiedImageError

APP="DONCULLER-TRADE47"; VERSION="V18.0"
WS=os.getenv("DERIV_WS_URL","wss://api.derivws.com/trading/v1/options/ws/public")
OR_URL="https://openrouter.ai/api/v1/chat/completions"
MODEL=os.getenv("OPENROUTER_MODEL","nvidia/nemotron-3.5-super-vl:free").strip()
TF={"M1":60,"M5":300,"M15":900,"M30":1800,"H1":3600,"H4":14400,"D1":86400}
MIN_RR=1.5
WAIT_BARS, MAX_BARS = 12, 100   # backtest: prazo para activar / duração máxima

st.set_page_config(page_title=APP,page_icon="🦁",layout="wide")
st.markdown("""<style>
.stApp{background:#071321;color:#edf4fb} section[data-testid="stSidebar"]{background:#0b1b2d}
.hero,.box{background:#0d2033;border:1px solid #24445e;border-radius:14px;padding:18px}
.buy{color:#25d887;font-size:30px;font-weight:800}.sell{color:#ff6874;font-size:30px;font-weight:800}
.wait{color:#ffc857;font-size:30px;font-weight:800}.small{color:#9fb3c8;font-size:13px}
div.stButton>button{background:#16865f;color:white;font-weight:700;min-height:46px}
</style>""",unsafe_allow_html=True)

def deriv(payload,timeout=25):
    ws=None
    try:
        ws=websocket.create_connection(WS,timeout=timeout)
        ws.send(json.dumps(payload))
        msg=json.loads(ws.recv())
        if msg.get("error"): raise RuntimeError(msg["error"].get("message","Erro Deriv"))
        return msg
    except (websocket.WebSocketException,OSError) as e:
        raise RuntimeError(f"Falha de ligação Deriv: {e}") from e
    finally:
        if ws: ws.close()

@st.cache_data(ttl=900,show_spinner=False)
def symbols():
    rows=deriv({"active_symbols":"brief","req_id":11}).get("active_symbols") or []
    out={}
    for x in rows:
        market=f"{x.get('market','')} {x.get('market_display_name','')}".lower()
        code=x.get("underlying_symbol") or x.get("symbol")
        if "synthetic" in market and code:
            name=x.get("underlying_symbol_name") or x.get("display_name") or code
            out[f"{name} · {code}"]=code
    if not out: raise RuntimeError("A Deriv não devolveu índices sintéticos.")
    return out

def candles(symbol,gran,count=5000):
    msg=deriv({"ticks_history":symbol,"adjust_start_time":1,"count":count,"end":"latest",
               "style":"candles","granularity":gran,"req_id":12})
    d=pd.DataFrame(msg.get("candles") or [])
    if len(d)<300: raise RuntimeError("Histórico insuficiente (mínimo 300 velas).")
    for c in ("open","high","low","close","epoch"): d[c]=pd.to_numeric(d[c],errors="coerce")
    d=d.dropna().sort_values("epoch").drop_duplicates("epoch")
    d=d[(d.high>=d[["open","close","low"]].max(axis=1))&(d.low<=d[["open","close"]].min(axis=1))]
    d=d[d.epoch+gran<=time.time()].reset_index(drop=True)  # só velas fechadas
    if len(d)<300: raise RuntimeError("Velas OHLC inválidas.")
    age=time.time()-(float(d.epoch.iloc[-1])+gran)
    if age>max(gran*2,180): raise RuntimeError("Dados antigos; análise cancelada.")
    return d,age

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
    d["fh"]=(h>h.shift(1))&(h>h.shift(2))&(h>h.shift(-1))&(h>h.shift(-2))
    d["fl"]=(l<l.shift(1))&(l<l.shift(2))&(l<l.shift(-1))&(l<l.shift(-2))
    return d

def plan(d):
    a,b=d.iloc[-1],d.iloc[-2]; p=float(a.close); atr=float(a.atr)
    buy=sell=0; br=[]; sr=[]
    if a.ema20>a.ema50 and p>a.ema20: buy+=2; br.append("EMA20/50 alinhadas para alta")
    if a.ema20<a.ema50 and p<a.ema20: sell+=2; sr.append("EMA20/50 alinhadas para baixa")
    if a.macd>a.macds: buy+=1; br.append("MACD positivo")
    elif a.macd<a.macds: sell+=1; sr.append("MACD negativo")
    if 50<a.rsi<68: buy+=1; br.append(f"RSI {a.rsi:.1f}")
    elif 32<a.rsi<50: sell+=1; sr.append(f"RSI {a.rsi:.1f}")
    if a.close>a.open and a.close>b.close: buy+=1; br.append("vela fechada compradora")
    elif a.close<a.open and a.close<b.close: sell+=1; sr.append("vela fechada vendedora")
    side="BUY" if buy>=3 and buy-sell>=2 else "SELL" if sell>=3 and sell-buy>=2 else "AGUARDAR"
    out=dict(side=side,buy=buy,sell=sell,price=p,atr=atr,rsi=float(a.rsi),br=br,sr=sr,
             entry=None,state="Sem operação validada")
    if side=="AGUARDAR" or not atr>0: out["side"]="AGUARDAR"; return out
    recent=d.iloc[-100:]; conf=recent.iloc[:-2]  # fractais já confirmados (sem olhar o futuro)
    lows=conf.loc[conf.fl,"low"].tail(8); highs=conf.loc[conf.fh,"high"].tail(8)
    swinglo=float(lows.min()) if len(lows) else float(recent.low.tail(20).min())
    swinghi=float(highs.max()) if len(highs) else float(recent.high.tail(20).max())
    half=max(.12*atr,abs(p)*.00002)
    if side=="BUY":
        anchor=min(p,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=min(swinglo-.25*atr,lo-.8*atr); risk=hi-sl
        tp=max(swinghi if swinghi>hi else hi+2*atr,hi+MIN_RR*risk)
        valid=sl<lo<hi<tp
    else:
        anchor=max(p,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=max(swinghi+.25*atr,hi+.8*atr); risk=sl-lo
        tp=min(swinglo if swinglo<lo else lo-2*atr,lo-MIN_RR*risk)
        valid=tp<lo<hi<sl
    entry=(lo+hi)/2; rr=abs(tp-entry)/abs(entry-sl)
    if min(abs(p-lo),abs(p-hi))>1.25*atr:
        out.update(side="AGUARDAR",state="Cenário expirado: preço longe da zona"); return out
    if not valid or rr<MIN_RR:
        out.update(side="AGUARDAR",state="Níveis rejeitados pela validação de risco"); return out
    out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp,rr=rr,state="ZONA PENDENTE — aguardar activação")
    return out

def backtest(d,spread):
    """Repete plan() no passado. Entrada no fecho da vela de confirmação; SL tem prioridade."""
    o,h,l,c=(d[k].to_numpy() for k in ("open","high","low","close"))
    res=[]; i=200; n=len(d)
    while i<n-1:
        p=plan(d.iloc[i-99:i+1])
        if p["entry"] is None: i+=1; continue
        s=1 if p["side"]=="BUY" else -1
        sl,tp=p["sl"],p["tp"]; fill=None; j=i
        for j in range(i+1,min(i+1+WAIT_BARS,n)):
            if (l[j]<=sl if s==1 else h[j]>=sl): break
            touched=l[j]<=p["hi"] if s==1 else h[j]>=p["lo"]
            if touched and s*(c[j]-o[j])>0:
                fill=c[j]+s*spread*p["atr"]; break
        if fill is None or s*(tp-fill)<=0 or s*(fill-sl)<=0: i=j+1; continue
        risk=s*(fill-sl); r=None; k=j
        for k in range(j+1,min(j+1+MAX_BARS,n)):
            if (l[k]<=sl if s==1 else h[k]>=sl):
                out=min(sl,o[k]) if s==1 else max(sl,o[k])
                r=s*(out-fill)/risk; break
            if (h[k]>=tp if s==1 else l[k]<=tp): r=s*(tp-fill)/risk; break
        if r is None and k==j+MAX_BARS: r=s*(c[k]-fill)/risk
        if r is not None: res.append(r)
        i=max(k,j+1)
    return np.array(res)

def stats(r):
    n=len(r)
    if n<2: return dict(n=n,ok=False)
    wins=r[r>0]; losses=-r[r<=0]
    aw=wins.mean() if len(wins) else 0; al=losses.mean() if len(losses) else 0
    low=r.mean()-1.96*r.std(ddof=1)/np.sqrt(n)
    halves=[x.mean() for x in np.array_split(r,2)]
    return dict(n=n,win=100*len(wins)/n,even=100*al/(aw+al) if aw+al else 0,mean=r.mean(),
                low=low,halves=halves,ok=n>=50 and low>0 and min(halves)>0)

def comment_image(img,meta,model):
    key=os.getenv("OPENROUTER_API_KEY","").strip()
    if not key: return "Comentário visual indisponível: falta OPENROUTER_API_KEY."
    im=ImageOps.exif_transpose(img).convert("RGB"); im.thumbnail((1300,1300))
    b=BytesIO(); im.save(b,"JPEG",quality=82)
    prompt=(f"Comenta em português, até 4 frases, apenas o que vês no screenshot. Activo {meta['display']}, timeframe {meta['tf']}. "
            "Diz se o activo ou timeframe visíveis não coincidem. Não alteres sinais nem níveis. Não inventes dados.")
    url="data:image/jpeg;base64,"+base64.b64encode(b.getvalue()).decode()
    payload={"model":model,"temperature":.1,"max_tokens":300,"messages":[{"role":"user","content":[
        {"type":"text","text":prompt},{"type":"image_url","image_url":{"url":url}}]}]}
    try:
        r=requests.post(OR_URL,headers={"Authorization":"Bearer "+key,"X-Title":APP},json=payload,timeout=(20,90))
        r.raise_for_status(); return str(r.json()["choices"][0]["message"]["content"])
    except Exception as e: return f"Comentário visual indisponível ({type(e).__name__}); níveis não alterados."

def f(x): return f"{x:.5f}".rstrip("0").rstrip(".")

st.markdown(f'<div class="hero"><div class="small">{VERSION} · ÍNDICES SINTÉTICOS · ENTRADA, SL E TP</div><h1>🦁 {APP}</h1></div>',unsafe_allow_html=True)
try:
    with st.sidebar:
        if st.button("🔄 Actualizar instrumentos"): symbols.clear()
        syms=symbols()
        chosen=st.selectbox("Índice sintético",sorted(syms))
        tf=st.selectbox("Timeframe",list(TF),index=1)
        spread=st.number_input("Custo/spread (fracção do ATR)",0.0,1.0,0.05,0.01)
        model=st.text_input("Modelo OpenRouter",MODEL)
except Exception as e:
    st.error(f"Não foi possível obter os instrumentos: {e}"); st.stop()

upload=st.file_uploader("Screenshot (opcional)",type=["png","jpg","jpeg","webp"])
img=None
if upload:
    try: img=Image.open(upload); img.load(); st.image(img,use_container_width=True)
    except (UnidentifiedImageError,OSError): img=None; st.error("Imagem inválida.")

if st.button("🦁 ANALISAR E TESTAR",use_container_width=True):
    st.session_state.pop("v18",None)
    try:
        with st.spinner("A analisar e a testar a estratégia no histórico..."):
            d,age=candles(syms[chosen],TF[tf]); d=indicators(d)
            meta={"display":chosen,"tf":tf}
            st.session_state["v18"]=dict(p=plan(d),s=stats(backtest(d,spread)),meta=meta,age=age,
                epoch=int(d.epoch.iloc[-1])+TF[tf],bars=len(d),
                visual=comment_image(img,meta,model.strip()) if img else None)
    except Exception as e: st.error(str(e))

res=st.session_state.get("v18")
if res:
    p,s=res["p"],res["s"]
    cls={"BUY":"buy","SELL":"sell","AGUARDAR":"wait"}[p["side"]]
    st.markdown(f'<div class="box"><div class="{cls}">{p["side"]}</div><b>{res["meta"]["display"]} · {res["meta"]["tf"]}</b></div>',unsafe_allow_html=True)
    st.subheader("Prova no histórico")
    if s["n"]>=2:
        st.write(f"**Operações:** {s['n']} em {res['bars']} velas · **Acerto:** {s['win']:.1f}% · **Acerto para empatar:** {s['even']:.1f}%")
        st.write(f"**Resultado médio:** {s['mean']:+.3f}R por operação (limite inferior 95%: {s['low']:+.3f}R) · **Metades:** {s['halves'][0]:+.3f}R / {s['halves'][1]:+.3f}R")
    else: st.write("Operações insuficientes para medir.")
    if s["ok"]: st.success("Passou o filtro neste histórico. Não garante o futuro; confirmar em Demo.")
    else: st.error("NÃO APROVADO: sem vantagem comprovada neste índice/timeframe. Não usar dinheiro real.")
    st.write(f"**Estado:** {p['state']} · BUY {p['buy']} / SELL {p['sell']} · RSI {p['rsi']:.1f}")
    st.write("**Evidências BUY:** "+("; ".join(p["br"]) or "nenhuma"))
    st.write("**Evidências SELL:** "+("; ".join(p["sr"]) or "nenhuma"))
    if p["entry"] is not None:
        st.info(f"**Zona de entrada:** {f(p['lo'])} – {f(p['hi'])}\n\n**Referência:** {f(p['entry'])}\n\n**SL:** {f(p['sl'])}\n\n**TP:** {f(p['tp'])}\n\n**RR:** 1:{p['rr']:.2f}"+("" if s["ok"] else "\n\n**Apenas para Demo.**"))
        word="comprador" if p["side"]=="BUY" else "vendedor"
        st.write(f"**Activação:** preço volta à zona e a vela fecha {word}. **Invalidação:** preço toca o SL antes da activação.")
    if res["visual"]: st.write("**Comentário visual:** "+res["visual"])
    st.caption(f"Fecho da última vela: {datetime.fromtimestamp(res['epoch'],timezone.utc):%Y-%m-%d %H:%M UTC} · idade na análise {int(res['age'])} s.")
st.divider()
st.caption("O histórico não prevê o futuro. Em Boom/Crash/Jump, os saltos podem executar o SL pior que o previsto. Testar muitos índices até um passar aumenta o risco de aprovação por sorte.")
