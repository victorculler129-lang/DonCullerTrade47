import os, json, time, re, base64
from io import BytesIO
from datetime import datetime, timezone
from html import escape
import requests, numpy as np, pandas as pd, streamlit as st, websocket
from PIL import Image, ImageOps, UnidentifiedImageError

APP="DONCULLER-TRADE47"; VERSION="V18.0 VISUAL"
WS=os.getenv("DERIV_WS_URL","wss://api.derivws.com/trading/v1/options/ws/public")
OR_URL="https://openrouter.ai/api/v1/chat/completions"
MODEL=os.getenv("OPENROUTER_MODEL","nvidia/nemotron-3.5-super-vl:free").strip()
TF={"M1":60,"M5":300,"M15":900,"M30":1800,"H1":3600,"H4":14400,"D1":86400}
MIN_RR=1.5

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
.order-type-box{background:linear-gradient(110deg,#24105b,#15112d);border:1px solid #8b5cf6;border-radius:11px;padding:12px;margin:0 0 10px;text-align:center;display:flex;flex-direction:column;gap:4px}.order-type-box span{font-size:12px;color:#c4b5fd;font-weight:900;letter-spacing:1px}.order-type-box strong{font-size:22px;color:#fff;font-weight:950}.order-type-box small{font-size:11px;color:#a5b4fc}.plan-status{background:#21154a;border:1px solid #8b5cf6;border-radius:10px;padding:10px;text-align:center;color:#e9d5ff;font-weight:800;margin-bottom:13px}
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
    d=d.iloc[:-1].copy().reset_index(drop=True) # última vela pode estar aberta
    age=time.time()-float(d.epoch.iloc[-1])
    if age>max(gran*2.5,900): raise RuntimeError("Dados demasiado antigos; análise cancelada.")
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
    d["fh"]=False; d["fl"]=False
    for i in range(2,len(d)-2):
        d.loc[i,"fh"]=h.iloc[i]>max(h.iloc[i-2],h.iloc[i-1],h.iloc[i+1],h.iloc[i+2])
        d.loc[i,"fl"]=l.iloc[i]<min(l.iloc[i-2],l.iloc[i-1],l.iloc[i+1],l.iloc[i+2])
    return d

def plan(d):
    """Motor direccional V17 preservado; risco/alvos calculados separadamente."""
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
    out=dict(side=side,buy=buy,sell=sell,price=price,atr=atr,rsi=float(a.rsi),ema20=float(a.ema20),ema50=float(a.ema50),
             macd=float(a.macd),macds=float(a.macds),br=br,sr=sr,lo=None,hi=None,entry=None,sl=None,tp=None,tp1=None,tp2=None,
             rr=None,rr1=None,rr2=None,obstacle=None,order_type=None,state="Sem operação validada",trigger="—",invalid="—",plan_quality="Sem plano")
    if side=="AGUARDAR": return out
    recent=d.iloc[-100:]; lows=recent.loc[recent.fl,"low"].tail(8); highs=recent.loc[recent.fh,"high"].tail(8)
    swinglo=float(lows.min()) if len(lows) else float(recent.low.tail(20).min())
    swinghi=float(highs.max()) if len(highs) else float(recent.high.tail(20).max())
    half=max(.12*atr,abs(price)*.00002)
    if side=="BUY":
        anchor=min(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=min(swinglo-.25*atr,lo-.8*atr); entry=(lo+hi)/2; risk=entry-sl
        tp1=entry+MIN_RR*risk
        structural=sorted(set(float(x) for x in highs if float(x)>tp1))
        tp2=structural[0] if structural else None
        obstacle_candidates=sorted(set(float(x) for x in highs if entry<float(x)<tp1))
        obstacle=obstacle_candidates[0] if obstacle_candidates else None
        rr2=(tp2-entry)/risk if tp2 is not None else None
        trigger=f"Esperar recuo à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente comprador."
        invalid=f"Fecho abaixo de {sl:.5f} ou quebra do fundo estrutural."
        valid=sl<lo<hi<tp1
        rr1=(tp1-entry)/risk
    else:
        anchor=max(price,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=max(swinghi+.25*atr,hi+.8*atr); entry=(lo+hi)/2; risk=sl-entry
        tp1=entry-MIN_RR*risk
        structural=sorted((float(x) for x in lows if float(x)<tp1),reverse=True)
        tp2=structural[0] if structural else None
        obstacle_candidates=sorted((float(x) for x in lows if tp1<float(x)<entry),reverse=True)
        obstacle=obstacle_candidates[0] if obstacle_candidates else None
        rr2=(entry-tp2)/risk if tp2 is not None else None
        trigger=f"Esperar subida à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente vendedora."
        invalid=f"Fecho acima de {sl:.5f} ou quebra do topo estrutural."
        valid=tp1<lo<hi<sl
        rr1=(entry-tp1)/risk
    # Classifica a ordem pela posição da entrada face ao último fecho confirmado.
    # LIMIT = entrada melhor que o preço actual; STOP = entrada após rompimento.
    if side == "BUY":
        order_type = "BUY LIMIT" if entry < price else ("BUY STOP" if entry > price else "BUY — preço coincidente")
    else:
        order_type = "SELL LIMIT" if entry > price else ("SELL STOP" if entry < price else "SELL — preço coincidente")
    if min(abs(price-lo),abs(price-hi))>1.25*atr:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,order_type=order_type,
                   state="CENÁRIO EXPIRADO — não entrar; actualizar análise",trigger="Preço afastado da zona planeada. Esperar nova configuração.",
                   invalid=invalid,plan_quality="Expirado")
        return out
    if not valid or not np.isfinite([entry,sl,tp1,rr1]).all() or risk<=0:
        out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,order_type=order_type,
                   state="Direcção identificada; plano sem níveis válidos",trigger=trigger,invalid=invalid,plan_quality="Rever níveis")
        return out
    quality="Plano com obstáculo intermédio" if obstacle is not None else "Plano técnico disponível"
    out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp1,tp1=tp1,tp2=tp2,rr=rr1,rr1=rr1,rr2=rr2,obstacle=obstacle,order_type=order_type,
               state="ZONA PENDENTE — aguardar activação",trigger=trigger,invalid=invalid,plan_quality=quality)
    return out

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
            with st.spinner("A obter velas fechadas e a validar os níveis..."):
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
        order_label=escape(p.get("order_type") or "Indeterminado")
        levels=f'''<div class="plan-status">{escape(entry_status)}</div>
        <div class="order-type-box"><span>TIPO DE ORDEM</span><strong>{order_label}</strong><small>Calculado face ao último fecho confirmado</small></div>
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
        st.write(f"**Activo:** {result['meta']['display']} · **Timeframe:** {tf} · **Fonte:** Deriv OHLC ({result['sym']})")
        st.write(f"**Último fecho confirmado:** {f(p['price'])}")
        st.write(f"**RSI:** {p['rsi']:.1f} | **EMA20:** {f(p['ema20'])} | **EMA50:** {f(p['ema50'])}")
        st.write(f"**MACD:** {f(p['macd'])} | **Sinal:** {f(p['macds'])} | **ATR:** {f(p['atr'])}")
        st.write("**Evidências BUY:** "+("; ".join(p["br"]) or "Sem confirmação."))
        st.write("**Evidências SELL:** "+("; ".join(p["sr"]) or "Sem confirmação."))
        st.write("**Activação:** "+p["trigger"])
        st.write("**Invalidação:** "+p["invalid"])
        if p["obstacle"] is not None: st.warning(f"Obstáculo estrutural antes do TP1: {f(p['obstacle'])}. Pode travar ou inverter o movimento.")
        else: st.write("**Obstáculo estrutural antes do TP1:** não detectado nos fractais recentes.")
        st.markdown("**Comentário visual**")
        st.write(result["visual"])
        st.caption(f"Última vela fechada: {datetime.fromtimestamp(result['epoch'],timezone.utc):%Y-%m-%d %H:%M UTC} · idade {int(result['age'])} s.")
else:
    st.info("Depois de escolher o activo e o timeframe na barra lateral e carregar o screenshot, toca em ANALISAR GRÁFICO.")

st.divider()
st.markdown('<div class="small">DonCullerTrade47 separa direcção do sinal e qualidade do plano. TP1 é projecção matemática de 1:1,50; TP2 depende de fractal estrutural válido. Não guarda histórico. A lista é dinâmica, mas limitada aos instrumentos que a Deriv disponibiliza nesta API. O SL considera estrutura e ATR; o TP respeita um RR mínimo planeado, mas nenhum método garante que o mercado o alcance. Testar primeiro em Demo.</div>',unsafe_allow_html=True)
