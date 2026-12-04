"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { ChartFrame, type Tip } from "@/components/charts/ChartFrame";

type Point = { date: string; close: number; ema20: number | null; ema50: number | null; rsi14: number | null };
type Change = { date: string; close: number; pct: number } | null;
type Reaction = { release_date: string; base_date: string | null; base_close: number | null; title: string; period: string;
  doc_id: string | null; changes: Record<string, Change>; note?: string };
type Pe = { value: number | null; price?: number; price_date?: string; note?: string;
  eps: { value: number; period_end: string; basis: string; doc_id: string; page: number | null } };
export type MarketRes = {
  symbol: string; source: string; fetched_at: string | null; stale: boolean; stale_reason?: string | null;
  last: { date: string; close: number }; indicators: { ema20: number | null; ema50: number | null; rsi14: number | null };
  pe: Pe | null; reactions: Reaction[]; series: Point[];
};

const rs = (v: number | null | undefined) => (v == null ? "—" : `Rs ${v.toLocaleString("en-PK", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const pct = (c: Change) => (c == null ? "—" : `${c.pct > 0 ? "+" : ""}${c.pct.toFixed(2)}%`);
const day = (d: string) => new Date(d + "T00:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

/** PSX daily prices for one company: close with EMA 20/50, RSI 14, P/E and the price
 *  reaction to each results announcement. All numbers come from /market (code, no AI). */
export function MarketPanel({ symbol, onPage }: { symbol: string; onPage: (doc_id: string, page: number) => void }) {
  const [res, setRes] = useState<MarketRes | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!symbol) return;
    // a slow download for the previous company must not overwrite the one now selected
    let current = true;
    setBusy(true); setErr(""); setRes(null);
    api<MarketRes>(`/market/${symbol}?days=250`)
      .then(r => { if (current) setRes(r); })
      .catch(e => { if (current) setErr(e.message); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [symbol]);

  if (busy) return <p className="loading"><span className="spinner" aria-hidden="true" />Loading PSX prices (the first load of the day takes about 15 seconds)…</p>;
  if (err) return <p className="notice">Share prices are not available: {err} The report figures below are not affected.</p>;
  if (!res || res.symbol !== symbol.toUpperCase()) return null;

  const ind = res.indicators;
  const trend = ind.ema20 != null && ind.ema50 != null
    ? (res.last.close > ind.ema20 && ind.ema20 > ind.ema50 ? "above both averages"
      : res.last.close < ind.ema20 && ind.ema20 < ind.ema50 ? "below both averages" : "between its averages")
    : "";

  return (
    <section className="market" aria-label="Share price">
      <h2>Share price</h2>
      {res.stale && <p className="notice">Showing the last saved prices. Today's download failed: {res.stale_reason}</p>}
      <dl className="market-stats">
        <div><dt>Last close</dt><dd>{rs(res.last.close)}</dd><dd className="hint">{day(res.last.date)}</dd></div>
        <div><dt>EMA 20</dt><dd>{rs(ind.ema20)}</dd></div>
        <div><dt>EMA 50</dt><dd>{rs(ind.ema50)}</dd></div>
        <div><dt>RSI 14</dt><dd>{ind.rsi14 ?? "—"}</dd>
          <dd className="hint">{ind.rsi14 == null ? "" : ind.rsi14 >= 70 ? "above 70" : ind.rsi14 <= 30 ? "below 30" : "between 30 and 70"}</dd></div>
        <div><dt>P/E</dt><dd>{res.pe?.value ?? "—"}</dd>
          <dd className="hint">{res.pe == null ? "no checked annual EPS"
            : res.pe.value == null ? res.pe.note
            : <>{res.pe.eps.basis} EPS Rs {res.pe.eps.value}, last 12 months to {day(res.pe.eps.period_end)} (FY{res.pe.eps.period_end.slice(0, 4)}{res.pe.eps.page != null && <>, <button type="button" className="text-btn"
                onClick={() => onPage(res.pe!.eps.doc_id, res.pe!.eps.page!)}>page {res.pe.eps.page}</button></>})</>}</dd></div>
      </dl>
      <PriceChart res={res} trend={trend} />
      {res.reactions.length > 0 && (
        <>
          <h3>Price after results announcements</h3>
          <p className="hint">Change from the last close before the announcement to the close 1, 3 and 5 trading days later. Prices move for many reasons, so this shows timing, not cause.</p>
          <table className="chart-table reactions">
            <thead><tr><th>Announced</th><th>Report</th><th className="num">Close before</th><th className="num">1 day</th><th className="num">3 days</th><th className="num">5 days</th></tr></thead>
            <tbody>{[...res.reactions].reverse().map(r => (
              <tr key={r.release_date + r.title}>
                <td>{day(r.release_date)}</td><td>{r.title}</td>
                <td className="num">{rs(r.base_close)}</td>
                <td className="num">{pct(r.changes["1"])}</td><td className="num">{pct(r.changes["3"])}</td><td className="num">{pct(r.changes["5"])}</td>
              </tr>))}</tbody>
          </table>
        </>
      )}
      <p className="hint">Source: {res.source}, downloaded {res.fetched_at ? new Date(res.fetched_at).toLocaleString("en-GB") : "earlier"}. EMA, RSI, P/E and price changes are calculated by code.</p>
    </section>
  );
}

function PriceChart({ res, trend }: { res: MarketRes; trend: string }) {
  const [tip, setTip] = useState<Tip>(null);
  const s = res.series;
  if (s.length < 2) return null;
  const W = 720, L = 60, R = 16, T = 16, H = 230, RH = 70, GAP = 26;
  const vals = s.flatMap(p => [p.close, p.ema20, p.ema50]).filter((v): v is number => v != null);
  const lo = Math.min(...vals), hi = Math.max(...vals), pad = (hi - lo) * 0.06 || 1;
  const x = (i: number) => L + (i / (s.length - 1)) * (W - L - R);
  const y = (v: number) => T + (1 - (v - (lo - pad)) / (hi - lo + 2 * pad)) * (H - T);
  const ry0 = H + GAP, ry = (v: number) => ry0 + (1 - v / 100) * RH;
  const line = (get: (p: Point) => number | null, yy: (v: number) => number) =>
    s.map((p, i) => { const v = get(p); return v == null ? "" : `${i && get(s[i - 1]) != null ? "L" : "M"}${x(i).toFixed(1)},${yy(v).toFixed(1)}`; }).join("");
  const first = s[0], last = s[s.length - 1];
  const change = ((last.close - first.close) / first.close) * 100;
  const takeaway = `${res.symbol} closed at ${rs(last.close)} on ${day(last.date)}, ${change >= 0 ? "up" : "down"} ${Math.abs(change).toFixed(1)}% since ${day(first.date)}${trend ? `, ${trend}` : ""}.`;
  const releases = res.reactions.map(r => s.findIndex(p => p.date >= r.release_date)).filter(i => i >= 0);
  const ticks = [0, Math.floor((s.length - 1) / 2), s.length - 1];
  const yTicks = [lo, (lo + hi) / 2, hi];

  const move = (e: { clientX: number; currentTarget: Element }) => {
    const box = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * W;
    const i = Math.max(0, Math.min(s.length - 1, Math.round(((px - L) / (W - L - R)) * (s.length - 1))));
    const p = s[i];
    setTip({ x: (x(i) / W) * 100, y: (y(p.close) / (H + GAP + RH + 20)) * 100,
      text: `${day(p.date)}: ${rs(p.close)} · EMA20 ${rs(p.ema20)} · RSI ${p.rsi14 ?? "—"}` });
  };

  return (
    <ChartFrame takeaway={takeaway}
      note="Daily close (solid), EMA 20 (dashed) and EMA 50 (dotted); lower panel RSI 14 with 30 and 70 lines. Vertical lines mark results announcements."
      tip={tip} head={["Date", "Close", "EMA 20", "EMA 50", "RSI 14"]}
      rows={s.slice(-30).reverse().map(p => [day(p.date), rs(p.close), rs(p.ema20), rs(p.ema50), p.rsi14 ?? "—"])}>
      <svg viewBox={`0 0 ${W} ${H + GAP + RH + 20}`} role="img" aria-label={takeaway} onMouseMove={move} onMouseLeave={() => setTip(null)}>
        {yTicks.map(v => <g key={v}><line x1={L} x2={W - R} y1={y(v)} y2={y(v)} className="grid" />
          <text x={L - 6} y={y(v) + 4} textAnchor="end" className="tick">{v.toFixed(0)}</text></g>)}
        {releases.map(i => <line key={i} x1={x(i)} x2={x(i)} y1={T} y2={ry0 + RH} className="release" />)}
        <path d={line(p => p.ema50, y)} className="ema50" />
        <path d={line(p => p.ema20, y)} className="ema20" />
        <path d={line(p => p.close, y)} className="price" />
        {[30, 70].map(v => <g key={v}><line x1={L} x2={W - R} y1={ry(v)} y2={ry(v)} className="grid" />
          <text x={L - 6} y={ry(v) + 4} textAnchor="end" className="tick">{v}</text></g>)}
        <text x={L} y={ry0 - 8} className="tick">RSI 14</text>
        <path d={line(p => p.rsi14, ry)} className="rsi" />
        {ticks.map(i => <text key={i} x={x(i)} y={ry0 + RH + 16} textAnchor={i === 0 ? "start" : i === s.length - 1 ? "end" : "middle"} className="tick">{day(s[i].date)}</text>)}
      </svg>
    </ChartFrame>
  );
}
