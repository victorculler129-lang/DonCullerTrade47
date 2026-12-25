"""DonCuller-Trader47 | IA Trading Chart Analyzer V1.0
Análise multi-timeframe de índices sintéticos Deriv. Não executa ordens.
Fluxo profissional: H4 Direcção -> H1 Estrutura -> M15 Fluxo -> M5 Entrada.
"""
import os
import json
import time
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import streamlit as st
import websocket
import plotly.graph_objects as go

APP_NAME = "DonCuller-Trader47"
PRODUCT_NAME = "IA Trading Chart Analyzer"
VERSION = "V1.0"
DERIV_APP_ID = os.getenv("DERIV_APP_ID", "1089").strip()
DERIV_WS = os.getenv("DERIV_WS_URL", f"wss://ws.derivws.com/websockets/v3?app_id={DERIV_APP_ID}").strip()
DB_PATH = os.getenv("DONCULLER_DB_PATH", "donculler_trades.sqlite3")
TIMEFRAMES = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400}
MIN_CANDLES = 220
ADX_TREND = 18

st.set_page_config(page_title=f"{APP_NAME} | {PRODUCT_NAME}", page_icon="🦁", layout="wide")
st.markdown("""
<style>
.stApp{background:#070d18;color:#edf3fb} section[data-testid="stSidebar"]{background:#0b1728}
.block-container{max-width:1450px;padding-top:1.1rem}
.hero{padding:20px;border:1px solid #29415f;border-radius:17px;background:linear-gradient(120deg,#0b1728,#14263d 55%,#0b1728);text-align:center;margin-bottom:16px}
.hero h1{font-size:clamp(27px,4vw,44px);font-weight:900;color:#fff;margin:0}
.hero p{color:#9fb6ce;margin:6px 0 0;letter-spacing:1px}
.panel{background:#0d1b2d;border:1px solid #263b55;border-radius:14px;padding:16px}
.signal{font-size:32px;font-weight:950;text-align:center;padding:14px;border-radius:11px;background:#101f32;border:1px solid #334a66}
.buy{color:#22d38b}.sell{color:#ff6878}.wait{color:#ffc857}.muted{color:#9fb3c8;font-size:13px}
div.stButton>button{min-height:43px;font-weight:800;border-radius:9px}
</style>""", unsafe_allow_html=True)


def deriv_request(payload, timeout=25, retries=2):
    """Pedido WebSocket isolado, com req_id único, timeout e repetição limitada."""
    last_error = None
    for attempt in range(retries + 1):
        ws = None
        req_id = int(time.time_ns() % 2_000_000_000)
        request = {**payload, "req_id": req_id}
        expected = next((k for k in payload if k not in ("req_id",)), None)
        try:
            ws = websocket.create_connection(DERIV_WS, timeout=timeout, enable_multithread=False)
            ws.send(json.dumps(request))
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    continue
                msg = json.loads(raw)
                if msg.get("req_id") not in (None, req_id):
                    continue
                if msg.get("error"):
                    err = msg["error"]
                    raise RuntimeError(f"Deriv: {err.get('code', 'API_ERROR')} — {err.get('message', 'pedido recusado')}")
                if msg.get("msg_type") == expected or (expected in msg and msg.get("req_id") == req_id):
                    return msg
            raise RuntimeError(f"Tempo limite: a Deriv não respondeu a '{expected}'.")
        except RuntimeError:
            raise
        except (websocket.WebSocketException, OSError, ValueError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(attempt + 1)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
    raise RuntimeError(f"Falha de ligação à Deriv: {last_error}")


@st.cache_data(ttl=600, show_spinner=False)
def get_active_symbols():
    data = deriv_request({"active_symbols": "brief"})
    items = data.get("active_symbols", [])
    if not isinstance(items, list) or not items:
        raise RuntimeError("A Deriv não devolveu instrumentos activos.")
    return items


def text_fields(item):
    keys = ("market", "market_display_name", "submarket", "submarket_display_name", "subgroup",
            "subgroup_display_name", "display_name", "underlying_symbol_name", "symbol", "underlying_symbol")
    return " ".join(str(item.get(k, "") or "").replace("_", " ").lower() for k in keys)


def is_synthetic(item):
    market = str(item.get("market", "") or "").lower()
    text = text_fields(item)
    return market in ("synthetic_index", "synthetic_indices") or any(x in text for x in
        ("synthetic", "derived", "continuous indices", "random index", "volatility index", "jump index", "step index"))


def instrument_family(item):
    text = text_fields(item)
    if "jump" in text:
        return "Jump Index"
    if "step" in text:
        return "Step Index"
    if "volatility" in text or "volatility" in str(item.get("submarket", "")).lower():
        return "Volatility Index"
    return None


def instrument_symbol(item):
    return item.get("underlying_symbol") or item.get("symbol")


def instrument_label(item):
    name = item.get("display_name") or item.get("underlying_symbol_name") or instrument_symbol(item)
    return f"{name} ({instrument_symbol(item)})"


def fetch_candles(symbol, granularity, count=1000):
    response = deriv_request({"ticks_history": symbol, "adjust_start_time": 1, "count": count,
                              "end": "latest", "style": "candles", "granularity": granularity}, timeout=30)
    rows = response.get("candles")
    if not isinstance(rows, list) or len(rows) < MIN_CANDLES + 1:
        raise RuntimeError(f"Histórico insuficiente em {granularity}s: {len(rows) if isinstance(rows, list) else 0} velas recebidas.")
    df = pd.DataFrame(rows)
    required = ["epoch", "open", "high", "low", "close"]
    if not all(c in df.columns for c in required):
        raise RuntimeError("A resposta da Deriv não contém todos os campos OHLC esperados.")
    for col in required:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=required).drop_duplicates("epoch").sort_values("epoch").reset_index(drop=True)
    valid = ((df.high >= df[["open", "close", "low"]].max(axis=1)) &
             (df.low <= df[["open", "close", "high"]].min(axis=1)) & (df.high >= df.low))
    df = df.loc[valid].reset_index(drop=True)
    # Exclui sempre a vela mais recente, que pode ainda estar em formação.
    df = df.iloc[:-1].copy().reset_index(drop=True)
    if len(df) < MIN_CANDLES:
        raise RuntimeError(f"Depois da validação restaram apenas {len(df)} velas fechadas.")
    age = max(0, time.time() - (float(df.epoch.iloc[-1]) + granularity))
    if age > max(granularity * 3, 1200):
        raise RuntimeError(f"Dados desactualizados: última vela fechada há {int(age)} segundos.")
    return df, age


def add_indicators(df):
    d = df.copy()
    c, h, l = d.close, d.high, d.low
    for n in (20, 50, 200):
        d[f"ema{n}"] = c.ewm(span=n, adjust=False).mean()
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    d["rsi"] = (100 - 100 / (1 + rs)).fillna(50)
    d["macd"] = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    d["macd_signal"] = d.macd.ewm(span=9, adjust=False).mean()
    prev = c.shift(1)
    tr = pd.concat([h-l, (h-prev).abs(), (l-prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    up, down = h.diff(), -l.diff()
    plus = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=d.index)
    minus = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=d.index)
    atr_safe = d.atr.replace(0, np.nan)
    d["plus_di"] = (100 * plus.ewm(alpha=1/14, adjust=False).mean() / atr_safe).fillna(0)
    d["minus_di"] = (100 * minus.ewm(alpha=1/14, adjust=False).mean() / atr_safe).fillna(0)
    dx = 100 * (d.plus_di-d.minus_di).abs() / (d.plus_di+d.minus_di).replace(0, np.nan)
    d["adx"] = dx.ewm(alpha=1/14, adjust=False).mean().fillna(0)
    # Fractais confirmados: dois candles fechados à direita.
    d["fractal_high"] = (h > h.shift(1)) & (h > h.shift(2)) & (h > h.shift(-1)) & (h > h.shift(-2))
    d["fractal_low"] = (l < l.shift(1)) & (l < l.shift(2)) & (l < l.shift(-1)) & (l < l.shift(-2))
    return d


def market_direction(h4):
    a, b = h4.iloc[-1], h4.iloc[-6]
    up = a.ema20 > a.ema50 and a.close > a.ema50 and a.ema50 > a.ema200 and a.ema50 > b.ema50
    down = a.ema20 < a.ema50 and a.close < a.ema50 and a.ema50 < a.ema200 and a.ema50 < b.ema50
    if up:
        return "ALTA", 2, "H4: tendência principal compradora (EMA 20/50/200 e inclinação)."
    if down:
        return "BAIXA", -2, "H4: tendência principal vendedora (EMA 20/50/200 e inclinação)."
    # Tendência direccional mais leve: não bloqueia oportunidades contra a tendência maior.
    if a.ema20 > a.ema50 and a.close > a.ema20:
        return "ALTA MODERADA", 1, "H4: preferência compradora, sem alinhamento completo."
    if a.ema20 < a.ema50 and a.close < a.ema20:
        return "BAIXA MODERADA", -1, "H4: preferência vendedora, sem alinhamento completo."
    return "LATERAL / TRANSIÇÃO", 0, "H4: mercado em transição; H1/M15/M5 podem validar uma oportunidade."


def market_structure(h1):
    highs = h1.loc[h1.fractal_high, ["epoch", "high"]].tail(4)
    lows = h1.loc[h1.fractal_low, ["epoch", "low"]].tail(4)
    if len(highs) >= 2 and len(lows) >= 2:
        hh = highs.high.iloc[-1] > highs.high.iloc[-2]
        hl = lows.low.iloc[-1] > lows.low.iloc[-2]
        lh = highs.high.iloc[-1] < highs.high.iloc[-2]
        ll = lows.low.iloc[-1] < lows.low.iloc[-2]
        if hh and hl:
            return "ALTA (HH + HL)", 3, "H1: sequência de topos e fundos ascendentes."
        if lh and ll:
            return "BAIXA (LH + LL)", -3, "H1: sequência de topos e fundos descendentes."
    a = h1.iloc[-1]
    if a.close > a.ema20 > a.ema50:
        return "ALTA EM FORMAÇÃO", 2, "H1: preço acima das EMA 20/50; estrutura ainda não totalmente confirmada."
    if a.close < a.ema20 < a.ema50:
        return "BAIXA EM FORMAÇÃO", -2, "H1: preço abaixo das EMA 20/50; estrutura ainda não totalmente confirmada."
    return "INDEFINIDA", 0, "H1: estrutura sem sequência clara de topos/fundos."


def flow_m15(m15):
    a, b = m15.iloc[-1], m15.iloc[-2]
    bullish = a.close > a.ema20 and a.ema20 > a.ema50 and a.macd > a.macd_signal
    bearish = a.close < a.ema20 and a.ema20 < a.ema50 and a.macd < a.macd_signal
    # Pullback recuperado/perdido: permite fluxo mesmo sem alinhamento perfeito das médias.
    bull_pullback = b.close < b.ema20 and a.close > a.ema20 and a.close > a.open
    bear_pullback = b.close > b.ema20 and a.close < a.ema20 and a.close < a.open
    if bullish or bull_pullback:
        return "COMPRADOR", 2, "M15: fluxo comprador" + (" com recuperação da EMA 20." if bull_pullback else " alinhado nas médias e MACD.")
    if bearish or bear_pullback:
        return "VENDEDOR", -2, "M15: fluxo vendedor" + (" com perda da EMA 20." if bear_pullback else " alinhado nas médias e MACD.")
    return "MISTO", 0, "M15: fluxo misto; sem domínio claro."


def entry_trigger(m5):
    a, b, c = m5.iloc[-1], m5.iloc[-2], m5.iloc[-3]
    bull_engulf = a.close > a.open and b.close < b.open and a.close >= b.open and a.open <= b.close
    bear_engulf = a.close < a.open and b.close > b.open and a.close <= b.open and a.open >= b.close
    bull_break = a.close > max(b.high, c.high)
    bear_break = a.close < min(b.low, c.low)
    bull_reclaim = a.close > a.ema20 and a.close > a.open and b.close <= b.ema20
    bear_reject = a.close < a.ema20 and a.close < a.open and b.close >= b.ema20
    buy = bull_engulf or bull_break or bull_reclaim
    sell = bear_engulf or bear_break or bear_reject
    if buy and not sell:
        detail = "M5: gatilho comprador confirmado por " + ("engolfo" if bull_engulf else "quebra de micro-máxima" if bull_break else "recuperação da EMA 20") + "."
        return 1, detail
    if sell and not buy:
        detail = "M5: gatilho vendedor confirmado por " + ("engolfo" if bear_engulf else "quebra de micro-mínima" if bear_break else "rejeição na EMA 20") + "."
        return -1, detail
    return 0, "M5: ainda sem gatilho claro de entrada."


def build_trade_plan(m5, side, rr, max_sl_atr):
    a = m5.iloc[-1]
    entry, atr = float(a.close), float(a.atr)
    if not np.isfinite(atr) or atr <= 0:
        return None, "ATR inválido; plano não calculado."
    recent = m5.iloc[-15:]
    if side == 1:
        fractals = recent.loc[recent.fractal_low, "low"]
        swing = float(fractals.iloc[-1]) if len(fractals) else float(recent.low.min())
        sl = min(swing - 0.15 * atr, entry - 0.65 * atr)
        risk = entry - sl
        tp1 = entry + rr * risk
        tp2 = entry + max(rr + 1.0, 2.5) * risk
    else:
        fractals = recent.loc[recent.fractal_high, "high"]
        swing = float(fractals.iloc[-1]) if len(fractals) else float(recent.high.max())
        sl = max(swing + 0.15 * atr, entry + 0.65 * atr)
        risk = sl - entry
        tp1 = entry - rr * risk
        tp2 = entry - max(rr + 1.0, 2.5) * risk
    if not (risk > 0 and 0.55 * atr <= risk <= max_sl_atr * atr):
        return None, f"Plano rejeitado: distância do stop ({risk/atr:.2f} ATR) fora dos limites."
    return {"entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "rr": rr, "risk_atr": risk/atr}, "Plano técnico calculado com base no M5; confirmar spread e preço no MT5."


def analyse_four_timeframes(symbol, rr, max_sl_atr):
    frames, ages = {}, {}
    for tf, seconds in (("H4", 14400), ("H1", 3600), ("M15", 900), ("M5", 300)):
        raw, age = fetch_candles(symbol, seconds, 1000 if tf in ("H4", "H1") else 700)
        frames[tf], ages[tf] = add_indicators(raw), age
    direction, h4_score, h4_note = market_direction(frames["H4"])
    structure, h1_score, h1_note = market_structure(frames["H1"])
    flow, m15_score, m15_note = flow_m15(frames["M15"])
    trigger, m5_note = entry_trigger(frames["M5"])
    # H4 é contexto, não bloqueio. Estrutura H1 e fluxo M15 têm maior peso.
    score_buy = max(h4_score, 0) + max(h1_score, 0) + max(m15_score, 0) + (2 if trigger == 1 else 0)
    score_sell = max(-h4_score, 0) + max(-h1_score, 0) + max(-m15_score, 0) + (2 if trigger == -1 else 0)
    # Uma reversão é permitida quando H1 + M15 + gatilho M5 concordam, mesmo contra H4.
    buy_valid = trigger == 1 and h1_score >= 2 and m15_score >= 2 and score_buy >= 6 and score_buy - score_sell >= 2
    sell_valid = trigger == -1 and h1_score <= -2 and m15_score <= -2 and score_sell >= 6 and score_sell - score_buy >= 2
    if buy_valid:
        side = "BUY"
        plan, plan_note = build_trade_plan(frames["M5"], 1, rr, max_sl_atr)
    elif sell_valid:
        side = "SELL"
        plan, plan_note = build_trade_plan(frames["M5"], -1, rr, max_sl_atr)
    else:
        side, plan, plan_note = "AGUARDAR", None, "Sem gatilho M5 alinhado com estrutura H1 e fluxo M15."
    if side != "AGUARDAR" and plan is None:
        side = "AGUARDAR"
    notes = [h4_note, h1_note, m15_note, m5_note]
    return {"side": side, "plan": plan, "plan_note": plan_note, "direction": direction,
            "structure": structure, "flow": flow, "h4_score": h4_score, "h1_score": h1_score,
            "m15_score": m15_score, "buy_score": score_buy, "sell_score": score_sell,
            "notes": notes, "frames": frames, "ages": ages, "rr": rr,
            "analysed_at": datetime.now(timezone.utc)}


def init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, asset TEXT NOT NULL,
            symbol TEXT NOT NULL, direction TEXT NOT NULL, entry REAL, sl REAL, tp1 REAL, tp2 REAL,
            outcome TEXT NOT NULL, notes TEXT DEFAULT '')""")


def save_trade(asset, symbol, side, plan, outcome, notes):
    with sqlite3.connect(DB_PATH) as con:
        con.execute("INSERT INTO trades(created_at,asset,symbol,direction,entry,sl,tp1,tp2,outcome,notes) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), asset, symbol, side,
                     plan["entry"], plan["sl"], plan["tp1"], plan["tp2"], outcome, notes))


def load_trades():
    with sqlite3.connect(DB_PATH) as con:
        return pd.read_sql_query("SELECT created_at AS 'Data/Hora', asset AS 'Activo', symbol AS 'Símbolo', direction AS 'Direcção', entry AS 'Entrada', sl AS 'Stop Loss', tp1 AS 'TP1', tp2 AS 'TP2', outcome AS 'Resultado', notes AS 'Notas' FROM trades ORDER BY id DESC", con)


def fmt_price(v):
    if v is None or not np.isfinite(v):
        return "—"
    v = float(v)
    return f"{v:,.2f}" if abs(v) >= 1000 else (f"{v:.4f}".rstrip("0").rstrip("."))


def draw_chart(m5, plan):
    d = m5.tail(180).copy()
    x = pd.to_datetime(d.epoch, unit="s", utc=True)
    fig = go.Figure(go.Candlestick(x=x, open=d.open, high=d.high, low=d.low, close=d.close, name="M5",
                                   increasing_line_color="#22d38b", decreasing_line_color="#ff6878"))
    for col, color in (("ema20", "#e8b84a"), ("ema50", "#58a6ff"), ("ema200", "#b48cff")):
        fig.add_scatter(x=x, y=d[col], name=col.upper(), line=dict(color=color, width=1.2))
    if plan:
        for key, label, color in (("entry", "Entrada", "#edf3fb"), ("sl", "SL", "#ff6878"),
                                  ("tp1", "TP1", "#22d38b"), ("tp2", "TP2", "#e8b84a")):
            fig.add_hline(y=plan[key], line_dash="dot", line_color=color, annotation_text=label)
    fig.update_layout(template="plotly_dark", height=490, margin=dict(l=0, r=0, t=10, b=0),
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#0c1626", xaxis_rangeslider_visible=False,
                      legend_orientation="h")
    st.plotly_chart(fig, use_container_width=True)


def main():
    st.markdown(f'<div class="hero"><h1>🦁 {APP_NAME}</h1><p>{PRODUCT_NAME} · {VERSION} · ÍNDICES SINTÉTICOS</p></div>', unsafe_allow_html=True)
    st.caption("Análise multi-timeframe: H4 Direcção → H1 Estrutura → M15 Fluxo → M5 Entrada. Apenas análise; não envia ordens ao MT5.")
    init_db()
    with st.sidebar:
        st.header("Mercado")
        if st.button("↻ Actualizar instrumentos", use_container_width=True):
            get_active_symbols.clear()
        try:
            all_items = get_active_symbols()
        except Exception as exc:
            st.error(str(exc))
            st.info("Confirma a Internet e tenta novamente.")
            st.stop()
        instruments = [x for x in all_items if is_synthetic(x) and instrument_family(x) and instrument_symbol(x)]
        # Remove duplicados por símbolo e ordena por família/nome.
        unique = {instrument_symbol(x): x for x in instruments}
        instruments = sorted(unique.values(), key=lambda x: (instrument_family(x), instrument_label(x).lower()))
        if not instruments:
            st.error("Não foram encontrados índices sintéticos reconhecidos na resposta da Deriv.")
            with st.expander("Diagnóstico dos metadados recebidos"):
                st.json(all_items[:8])
            st.stop()
        families = list(dict.fromkeys(instrument_family(x) for x in instruments))
        family = st.selectbox("Família", families)
        choices = [x for x in instruments if instrument_family(x) == family]
        selected = st.selectbox("Activo", choices, format_func=instrument_label)
        symbol = instrument_symbol(selected)
        st.divider()
        rr = st.selectbox("Risco/retorno TP1", [1.5, 2.0, 2.5], index=1, format_func=lambda x: f"1:{x:.1f}")
        max_sl_atr = st.selectbox("Stop máximo", [2.0, 2.5, 3.0], index=2, format_func=lambda x: f"{x:.1f} ATR")
        st.caption("Timeframes fixos: H4 / H1 / M15 / M5")
    c1, c2 = st.columns([1, 3])
    with c1:
        run = st.button("🦁 ANALISAR MERCADO", type="primary", use_container_width=True)
    with c2:
        st.caption(f"Instrumento seleccionado: {instrument_label(selected)}")
    if run:
        try:
            with st.spinner("A analisar H4, H1, M15 e M5 com velas fechadas..."):
                st.session_state.analysis = {**analyse_four_timeframes(symbol, rr, max_sl_atr),
                                            "symbol": symbol, "asset": instrument_label(selected)}
        except Exception as exc:
            st.session_state.pop("analysis", None)
            st.error(f"Análise não concluída: {exc}")
    result = st.session_state.get("analysis")
    if result and result["symbol"] != symbol:
        result = None
    if result:
        p = result["plan"]
        side = result["side"]
        css = {"BUY": "buy", "SELL": "sell", "AGUARDAR": "wait"}[side]
        st.markdown(f'<div class="signal {css}">{side}</div>', unsafe_allow_html=True)
        st.caption(f"{result['asset']} · analisado em {result['analysed_at']:%d/%m/%Y %H:%M:%S UTC}")
        st.subheader("Leitura profissional do mercado")
        cols = st.columns(4)
        for col, tf, title, value in zip(cols, ("H4", "H1", "M15", "M5"),
                                         ("DIRECÇÃO", "ESTRUTURA", "FLUXO", "ENTRADA"),
                                         (result["direction"], result["structure"], result["flow"], "GATILHO CONFIRMADO" if side != "AGUARDAR" else "SEM GATILHO")):
            col.metric(f"{tf} · {title}", value)
        st.subheader("Plano de operação")
        if p:
            cols = st.columns(5)
            for col, label, value in zip(cols, ("Entrada M5", "Stop Loss", "Take Profit 1", "Take Profit 2", "Risco (ATR)"),
                                         (fmt_price(p["entry"]), fmt_price(p["sl"]), fmt_price(p["tp1"]), fmt_price(p["tp2"]), f"{p['risk_atr']:.2f}")):
                col.metric(label, value)
            st.info(result["plan_note"])
        else:
            st.warning(result["plan_note"])
        with st.expander("Confirmações e diagnóstico por timeframe", expanded=True):
            for note in result["notes"]:
                st.write("• " + note)
            st.write(f"Pontuação de confluência — BUY: {result['buy_score']} | SELL: {result['sell_score']}. Não representa probabilidade de vitória.")
            st.write("Idade das últimas velas fechadas: " + " · ".join(f"{tf}: {int(age)}s" for tf, age in result["ages"].items()))
        draw_chart(result["frames"]["M5"], p)
        if p:
            st.subheader("Registar operação executada no MT5")
            with st.form("trade_result", clear_on_submit=True):
                outcome = st.selectbox("Resultado", ["WIN", "LOSS", "CANCELADA"])
                notes = st.text_input("Notas (opcional)")
                save = st.form_submit_button("Guardar no diário")
                if save:
                    save_trade(result["asset"], symbol, side, p, outcome, notes)
                    st.success("Operação guardada na base de dados local.")
        else:
            st.caption("O diário só permite registar uma operação quando existe BUY/SELL e plano válido.")
    st.divider()
    st.subheader("Diário de operações")
    try:
        log = load_trades()
        if log.empty:
            st.info("Ainda não existem operações registadas.")
        else:
            completed = log[log.Resultado.isin(["WIN", "LOSS"])]
            wins = int((completed.Resultado == "WIN").sum())
            losses = int((completed.Resultado == "LOSS").sum())
            cancelled = int((log.Resultado == "CANCELADA").sum())
            cols = st.columns(4)
            cols[0].metric("WIN", wins)
            cols[1].metric("LOSS", losses)
            cols[2].metric("CANCELADAS", cancelled)
            cols[3].metric("Taxa de acerto", f"{wins/len(completed):.1%}" if len(completed) else "—")
            st.dataframe(log, use_container_width=True, hide_index=True)
            st.download_button("⬇️ Exportar diário CSV", log.to_csv(index=False).encode("utf-8-sig"),
                               "DonCuller-Trader47_diario.csv", "text/csv")
    except Exception as exc:
        st.error(f"Não foi possível carregar o diário: {exc}")
    st.caption("A pontuação mede confluência técnica, não taxa de vitória. A base SQLite guarda os registos no disco disponível ao serviço; no Render, configura um Persistent Disk para manter os dados após reinícios/deploys.")


if __name__ == "__main__":
    main()
