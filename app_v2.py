import os, json, time, re
from datetime import datetime, timezone
import numpy as np, pandas as pd, streamlit as st, websocket

APP="DONCULLER-TRADE47"; VERSION="V17.0"
WS=os.getenv("DERIV_WS_URL","wss://api.derivws.com/trading/v1/options/ws/public")
OR_URL="https://openrouter.ai/api/v1/chat/completions"
MODEL=os.getenv("OPENROUTER_MODEL","nvidia/nemotron-3.5-super-vl:free").strip()
TF={"M1":60,"M5":300,"M15":900,"M30":1800,"H1":3600,"H4":14400,"D1":86400}
MIN_RR=1.5

st.set_page_config(page_title=APP,page_icon="🦁",layout="wide")
st.markdown("""<style>
.stApp{background:#071321;color:#edf4fb} section[data-testid="stSidebar"]{background:#0b1b2d}
.hero,.box{background:#0d2033;border:1px solid #24445e;border-radius:14px;padding:18px}
.buy{color:#25d887;font-size:30px;font-weight:800}.sell{color:#ff6874;font-size:30px;font-weight:800}
.wait{color:#ffc857;font-size:30px;font-weight:800}.small{color:#9fb3c8;font-size:13px}
div.stButton>button{background:#16865f;color:white;font-weight:700;min-height:46px}
</style>""",unsafe_allow_html=True)

def deriv(payload, timeout=30, retries=1):
    """Pedido público à Deriv; só aceita a resposta correspondente ao req_id."""
    expected = next(iter(payload), None)
    if not expected:
        raise ValueError("Pedido Deriv vazio.")
    last_error = None
    for attempt in range(retries + 1):
        ws = None
        req_id = int(time.time_ns() % 2_000_000_000)
        request = {**payload, "req_id": req_id}
        try:
            ws = websocket.create_connection(WS, timeout=timeout, enable_multithread=False)
            ws.send(json.dumps(request))
            deadline = time.time() + timeout
            while time.time() < deadline:
                try: raw = ws.recv()
                except websocket.WebSocketTimeoutException: continue
                if not raw: continue
                msg = json.loads(raw)
                if msg.get("req_id") != req_id: continue
                if msg.get("error"):
                    err = msg["error"]
                    raise RuntimeError(f"Deriv {err.get('code', 'API_ERROR')}: {err.get('message', 'pedido recusado')}")
                if msg.get("msg_type") == expected or expected in msg: return msg
            raise TimeoutError(f"Tempo limite: a Deriv não respondeu a '{expected}' (req_id={req_id}).")
        except websocket.WebSocketBadStatusException as e:
            status = getattr(e, "status_code", "?")
            detail = str(e)
            last_error = ("HTTP 530 / Cloudflare 1016: falha na resolução do servidor de origem da Deriv."
                          if status == 530 or "1016" in detail else f"Handshake WebSocket recusado (HTTP {status}): {detail}")
            if attempt < retries: time.sleep(attempt + 1)
        except (websocket.WebSocketException, OSError, ValueError, TimeoutError) as e:
            last_error = str(e)
            if attempt < retries: time.sleep(attempt + 1)
        except RuntimeError:
            raise
        finally:
            if ws is not None:
                try: ws.close()
                except Exception: pass
    raise RuntimeError(f"Falha de ligação à Deriv: {last_error}")


@st.cache_data(ttl=900,show_spinner=False)
def symbols():
    x=deriv({"active_symbols":"brief"}).get("active_symbols")
    if not isinstance(x,list) or not x: raise RuntimeError("A Deriv não devolveu instrumentos.")
    return x

def txt(x): return re.sub(r"\s+"," ",str(x or "")).strip()
def category(x):
    z=" ".join(txt(x.get(k)) for k in ("market_display_name","market","submarket_display_name","submarket","display_name")).lower()
    if any(k in z for k in ("synthetic","derived","continuous")): return "Índices sintéticos"
    return "FORA DO ESCOPO"
def label(x):
    return f"{txt(x.get('display_name') or x.get('underlying_symbol_name') or x.get('symbol'))} · {txt(x.get('underlying_symbol') or x.get('symbol'))}"

def candles(symbol,gran,count=300):
    msg=deriv({"ticks_history":symbol,"adjust_start_time":1,"count":count,"end":"latest","start":1,"style":"candles","granularity":gran,})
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
    if age>max(gran*2.5, 120): raise RuntimeError(f"Dados OHLC desactualizados ({int(age)} s); análise cancelada.")
    return d,age

def indicators(d):
    d=d.copy(); c,h,l=d.close,d.high,d.low
    d["ema20"]=c.ewm(span=20,adjust=False).mean(); d["ema50"]=c.ewm(span=50,adjust=False).mean(); d["ema200"]=c.ewm(span=200,adjust=False).mean()
    delta=c.diff(); g=delta.clip(lower=0).ewm(alpha=1/14,adjust=False).mean()
    loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False).mean()
    rs=g/loss.replace(0,np.nan)
    d["rsi"]=100-100/(1+rs)
    d.loc[(loss==0)&(g>0),"rsi"]=100
    d.loc[(loss==0)&(g==0),"rsi"]=50
    d["rsi"]=d["rsi"].fillna(50)
    d["macd"]=c.ewm(span=12,adjust=False).mean()-c.ewm(span=26,adjust=False).mean()
    d["macds"]=d.macd.ewm(span=9,adjust=False).mean()
    prev=c.shift(1); tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1)
    d["atr"]=tr.ewm(alpha=1/14,adjust=False).mean()
    up=h.diff(); down=-l.diff()
    plus_dm=up.where((up>down)&(up>0),0.0)
    minus_dm=down.where((down>up)&(down>0),0.0)
    atr_s=tr.ewm(alpha=1/14,adjust=False).mean()
    plus_di=100*plus_dm.ewm(alpha=1/14,adjust=False).mean()/atr_s.replace(0,np.nan)
    minus_di=100*minus_dm.ewm(alpha=1/14,adjust=False).mean()/atr_s.replace(0,np.nan)
    dx=100*(plus_di-minus_di).abs()/(plus_di+minus_di).replace(0,np.nan)
    d["adx"]=dx.ewm(alpha=1/14,adjust=False).mean().fillna(0)
    d["plus_di"]=plus_di.fillna(0); d["minus_di"]=minus_di.fillna(0)
    d["fh"]=False; d["fl"]=False
    for i in range(2,len(d)-2):
        d.loc[i,"fh"]=h.iloc[i]>max(h.iloc[i-2],h.iloc[i-1],h.iloc[i+1],h.iloc[i+2])
        d.loc[i,"fl"]=l.iloc[i]<min(l.iloc[i-2],l.iloc[i-1],l.iloc[i+1],l.iloc[i+2])
    return d

def plan(d):
    a,b=d.iloc[-1],d.iloc[-2]; p=float(a.close); atr=float(a.atr)
    if not np.isfinite(atr) or atr<=0: raise RuntimeError("ATR inválido.")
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
    out=dict(side=side,buy=buy,sell=sell,price=p,atr=atr,rsi=float(a.rsi),ema20=float(a.ema20),ema50=float(a.ema50),
             macd=float(a.macd),macds=float(a.macds),br=br,sr=sr,lo=None,hi=None,entry=None,sl=None,tp=None,rr=None,
             state="Sem operação validada",trigger="—",invalid="—")
    if side=="AGUARDAR": return out
    recent=d.iloc[-100:]; lows=recent.loc[recent.fl,"low"].tail(8); highs=recent.loc[recent.fh,"high"].tail(8)
    swinglo=float(lows.min()) if len(lows) else float(recent.low.tail(20).min())
    swinghi=float(highs.max()) if len(highs) else float(recent.high.tail(20).max())
    half=max(.12*atr,abs(p)*.00002)
    if side=="BUY":
        anchor=min(p,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=min(swinglo-.25*atr,lo-.8*atr); risk=hi-sl
        tp=max(swinghi if swinghi>hi else hi+2*atr,hi+MIN_RR*risk)
        entry=(lo+hi)/2; rr=(tp-entry)/(entry-sl)
        trigger=f"Esperar recuo à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente comprador."
        invalid=f"Fecho abaixo de {sl:.5f} ou quebra do fundo estrutural."
        valid=sl<lo<hi<tp
    else:
        anchor=max(p,float(a.ema20)); lo,hi=anchor-half,anchor+half
        sl=max(swinghi+.25*atr,hi+.8*atr); risk=sl-lo
        tp=min(swinglo if swinglo<lo else lo-2*atr,lo-MIN_RR*risk)
        entry=(lo+hi)/2; rr=(entry-tp)/(sl-entry)
        trigger=f"Esperar subida à zona {lo:.5f}–{hi:.5f} e fecho de vela novamente vendedora."
        invalid=f"Fecho acima de {sl:.5f} ou quebra do topo estrutural."
        valid=tp<lo<hi<sl
    # Não perseguir uma entrada que já ficou demasiado distante.
    if min(abs(p-lo),abs(p-hi))>1.25*atr:
        out["state"]="CENÁRIO EXPIRADO — não entrar; actualizar análise"
        out["trigger"]="Preço afastado da zona planeada. Esperar nova configuração."
        return out
    if not valid or not np.isfinite([entry,sl,tp,rr]).all() or rr<MIN_RR:
        out["side"]="AGUARDAR"; out["state"]="Níveis rejeitados pela validação de risco"
        return out
    out.update(lo=lo,hi=hi,entry=entry,sl=sl,tp=tp,rr=rr,state="ZONA PENDENTE — aguardar activação",trigger=trigger,invalid=invalid)
    return out


def trend_state(d):
    a=d.iloc[-1]
    if a.ema20>a.ema50 and a.close>a.ema20: return "ALTA"
    if a.ema20<a.ema50 and a.close<a.ema20: return "BAIXA"
    return "LATERAL/MISTA"

def analyse_multi(symbol):
    frames={}
    for tf_name in ("H4","H1","M15","M5"):
        d,age=candles(symbol,TF[tf_name],300)
        frames[tf_name]=(indicators(d),age)
    base=plan(frames["M5"][0])
    states={k:trend_state(v[0]) for k,v in frames.items()}
    # Higher timeframes inform confidence; they do not veto a valid M5 setup.
    buy_align=sum(states[k]=="ALTA" for k in ("H4","H1","M15"))
    sell_align=sum(states[k]=="BAIXA" for k in ("H4","H1","M15"))
    base["alignment_buy"]=buy_align
    base["alignment_sell"]=sell_align
    base["timeframes"]=states
    base["adx"]=float(frames["M5"][0].iloc[-1].adx)
    base["ema200"]=float(frames["M5"][0].iloc[-1].ema200)
    base["tp1"]=base.get("tp")
    base["tp2"]=None
    if base["side"]=="BUY" and base.get("entry") is not None:
        base["tp2"]=base["entry"]+2.5*(base["entry"]-base["sl"])
    elif base["side"]=="SELL" and base.get("entry") is not None:
        base["tp2"]=base["entry"]-2.5*(base["sl"]-base["entry"])
    # Avoid taking a countertrend M5 signal against all three context frames.
    if base["side"]=="BUY" and sell_align==3:
        base["side"]="AGUARDAR"; base["state"]="Conflito: H4, H1 e M15 em baixa"
        base["entry"]=base["sl"]=base["tp"]=base["tp1"]=base["tp2"]=base["rr"]=None
    if base["side"]=="SELL" and buy_align==3:
        base["side"]="AGUARDAR"; base["state"]="Conflito: H4, H1 e M15 em alta"
        base["entry"]=base["sl"]=base["tp"]=base["tp1"]=base["tp2"]=base["rr"]=None
    return base,frames

st.markdown(f'<div class="hero"><div class="small">{VERSION} · ANÁLISE TÉCNICA MULTI-TIMEFRAME</div><h1>🦁 {APP}</h1><span class="small">ÍNDICES SINTÉTICOS DERIV · DADOS OHLC · EXECUÇÃO MANUAL</span></div>',unsafe_allow_html=True)

with st.sidebar:
    st.subheader("Configuração")
    if st.button("🔄 Actualizar instrumentos"): symbols.clear()
    try:
        rows=symbols()
        synthetic=[x for x in rows if category(x)=="Índices sintéticos"]
        if not synthetic: raise RuntimeError("A Deriv não devolveu índices sintéticos activos.")
        opts=sorted(synthetic,key=label)
        chosen=st.selectbox("Índice Sintético",[label(x) for x in opts])
        item=next(x for x in opts if label(x)==chosen)
    except Exception as e:
        st.error(f"Deriv indisponível: {e}")
        item=None
    st.caption("A análise usa H4, H1, M15 e M5. O M5 determina o gatilho; os restantes timeframes dão contexto.")

st.subheader("Análise do mercado")
st.write("Selecciona o instrumento e solicita uma análise baseada exclusivamente em velas OHLC fechadas da Deriv.")
run=st.button("🦁 ANALISAR ÍNDICE",use_container_width=True,disabled=item is None)

if run and item is not None:
    symbol=item.get("underlying_symbol") or item.get("symbol")
    try:
        with st.spinner("A obter e validar dados H4, H1, M15 e M5 da Deriv..."):
            result,frames=analyse_multi(symbol)
            st.session_state["v17_result"]={"result":result,"frames":frames,"symbol":symbol,"name":chosen,"when":datetime.now(timezone.utc).isoformat()}
    except Exception as e:
        st.error(f"Análise cancelada: {e}")

saved=st.session_state.get("v17_result")
if saved:
    p=saved["result"]
    css={"BUY":"buy","SELL":"sell","AGUARDAR":"wait"}[p["side"]]
    st.markdown(f'<div class="box"><div class="{css}">{p["side"]}</div><b>{saved["name"]}</b><br><span class="small">Dados Deriv · {saved["symbol"]}</span></div>',unsafe_allow_html=True)
    c1,c2,c3=st.columns(3)
    c1.metric("Pontuação BUY",p["buy"])
    c2.metric("Pontuação SELL",p["sell"])
    c3.metric("ADX M5",f'{p["adx"]:.1f}')
    st.caption("Pontuação técnica não representa probabilidade de vitória.")
    st.subheader("Contexto multi-timeframe")
    st.table([{"Timeframe":k,"Leitura":v,"Função":{"H4":"Direcção","H1":"Estrutura","M15":"Fluxo","M5":"Entrada"}[k]} for k,v in p["timeframes"].items()])
    st.subheader("Confirmações V17")
    st.write("**BUY:** "+("; ".join(p["br"]) or "Sem confirmação."))
    st.write("**SELL:** "+("; ".join(p["sr"]) or "Sem confirmação."))
    st.write(f'**RSI M5:** {p["rsi"]:.1f} · **EMA20:** {f(p["ema20"])} · **EMA50:** {f(p["ema50"])} · **EMA200:** {f(p["ema200"])}')
    st.write(f'**MACD:** {f(p["macd"])} · **Sinal:** {f(p["macds"])} · **ATR:** {f(p["atr"])}')
    st.write(f'**Estado:** {p["state"]}')
    if p.get("entry") is not None:
        st.success(f'**Zona de entrada:** {f(p["lo"])} – {f(p["hi"])}  \n**Referência:** {f(p["entry"])}')
        st.write(f'**Stop Loss:** {f(p["sl"])}')
        st.write(f'**Take Profit 1:** {f(p["tp1"])}')
        st.write(f'**Take Profit 2:** {f(p["tp2"])}')
        st.write(f'**Risco/retorno até TP1:** 1:{p["rr"]:.2f}')
        st.warning("A zona é pendente: esperar o preço chegar e confirmar o gatilho. Não entrar apenas porque apareceu BUY/SELL.")
    else:
        st.info("Não existe plano operacional válido neste momento. Não forçar entrada.")
    st.caption("Dados da última vela fechada por timeframe:")
    for k,(d,age) in saved["frames"].items():
        st.write(f'**{k}:** {datetime.fromtimestamp(int(d.epoch.iloc[-1]),timezone.utc):%Y-%m-%d %H:%M UTC} · atraso {int(age)} s')
    st.caption("Ferramenta de apoio à decisão. Não envia ordens e não garante resultados. Validar primeiro em conta Demo.")
