import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import "./HqView.css";

const API_URL = import.meta.env.VITE_API_URL ?? "";

const MONTH_NAMES = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

function monthLabel(yyyyMm) {
  const m = /^(\d{4})-(\d{2})$/.exec(yyyyMm || "");
  if (!m) return yyyyMm || "";
  return `${MONTH_NAMES[parseInt(m[2], 10) - 1]} ${m[1]}`;
}

function storeName(domain) {
  if (!domain) return "Your store";
  const base = domain.replace(/\.myshopify\.com$/, "");
  return base
    .split("-")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(" ");
}

/* Verity HQ -- the Morning Glance (Direction A): one screen, four
   products with one outcome each, readable in ten seconds. Everything
   rendered here comes from GET /api/cost/hq/morning_glance/; a product
   with no real data source in the cost app arrives as an honest
   "not running yet" panel, never a sample figure. Depth follows the
   alignment board: headline + trend on the card, the monthly detail
   one tap away. */
function ShopperCard({ panel }) {
  const [showTrend, setShowTrend] = useState(false);
  if (!panel) return null;

  return (
    <section className="hq-card hq-card--shopper">
      <h2>Shopper</h2>
      <p className="hq-card__sub">Your customer assistant</p>
      {panel.status === "live" ? (
        <>
          <div className="hq-score">
            <span className="hq-score__value">{Math.round(panel.headline_score)}</span>
            <span className="hq-score__of">/ 100</span>
            {panel.trend_delta != null && panel.trend_delta !== 0 && (
              <span
                className={
                  "hq-score__delta " +
                  (panel.trend_delta > 0 ? "hq-score__delta--up" : "hq-score__delta--down")
                }
              >
                {panel.trend_delta > 0 ? "▲" : "▼"} {Math.abs(panel.trend_delta)} vs last month
              </span>
            )}
            {panel.trend_delta === 0 && (
              <span className="hq-score__delta">Steady vs last month</span>
            )}
          </div>
          <p className="hq-card__line">
            Accuracy score for {monthLabel(panel.headline_month)}
          </p>
          <p className="hq-card__line">
            <strong>{panel.conversations.this_month}</strong> conversations handled
            this month
            {panel.conversations.last_month > 0 &&
              ` (${panel.conversations.last_month} last month)`}
          </p>
          {panel.trend.length > 1 && (
            <>
              <button
                type="button"
                className="hq-card__toggle"
                onClick={() => setShowTrend((v) => !v)}
              >
                {showTrend ? "Hide monthly trend" : "See monthly trend"}
              </button>
              {showTrend && (
                <ul className="hq-trend">
                  {[...panel.trend].reverse().map((t) => (
                    <li key={t.month}>
                      <span>{monthLabel(t.month)}</span>
                      <span>
                        {Math.round(t.mean_score)} · {t.scored_chats} graded
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      ) : (
        <p className="hq-card__empty">{panel.message}</p>
      )}
    </section>
  );
}

function NotRunningCard({ panel }) {
  if (!panel) return null;
  const subs = {
    Pulse: "Your catalogue, kept complete and fresh",
    Shelf: "Your prices, set by your rules",
    Backoffice: "The back-office work, handled",
  };
  return (
    <section className="hq-card">
      <h2>{panel.product}</h2>
      <p className="hq-card__sub">{subs[panel.product] ?? ""}</p>
      <p className="hq-card__empty">{panel.message}</p>
    </section>
  );
}

function HqView() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  const shop = searchParams.get("shop");

  useEffect(() => {
    const params = new URLSearchParams();
    if (shop) params.set("shop", shop);
    const qs = params.toString();
    let cancelled = false;
    fetch(`${API_URL}/api/cost/hq/morning_glance/${qs ? `?${qs}` : ""}`, {
      credentials: "include",
    })
      .then(async (res) => {
        if (res.status === 401 || res.status === 403) {
          navigate("/");
          return;
        }
        if (!res.ok) throw new Error(`hq ${res.status}`);
        const body = await res.json();
        if (!cancelled) setData(body);
      })
      .catch(() => {
        if (!cancelled) {
          setError("Couldn't load your morning glance. Try again in a moment.");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [navigate, shop]);

  if (error) {
    return (
      <div className="hq">
        <div className="hq__wrap">
          <p className="hq__error">{error}</p>
        </div>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="hq">
        <div className="hq__wrap">
          <p className="hq__loading">Loading your morning glance…</p>
        </div>
      </div>
    );
  }

  const today = new Date().toLocaleDateString("en-CA", {
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric",
  });

  return (
    <div className="hq">
      <div className="hq__wrap">
        <header className="hq__top">
          <div>
            <h1>{storeName(data.store)}</h1>
            <p className="hq__date">{today} — your store at a glance</p>
          </div>
          {data.stores && data.stores.length > 1 && (
            <label className="hq__picker">
              Store{" "}
              <select
                value={data.store ?? ""}
                onChange={(e) => {
                  const next = new URLSearchParams(searchParams);
                  if (e.target.value) next.set("shop", e.target.value);
                  else next.delete("shop");
                  setSearchParams(next);
                }}
              >
                <option value="" disabled>
                  Choose a store
                </option>
                {data.stores.map((s) => (
                  <option key={s.shop} value={s.shop}>
                    {storeName(s.shop)}
                  </option>
                ))}
              </select>
            </label>
          )}
        </header>

        {data.needs_store_selection ? (
          <p className="hq__pick">
            Pick your store above — each store's glance shows only its own
            numbers.
          </p>
        ) : (
          <>
            {data.attention && (
              <p className="hq-attention">{data.attention.text}</p>
            )}
            <div className="hq-grid">
              <ShopperCard panel={data.products?.shopper} />
              <NotRunningCard panel={data.products?.pulse} />
              <NotRunningCard panel={data.products?.shelf} />
              <NotRunningCard panel={data.products?.backoffice} />
            </div>
            <footer className="hq-plan">
              {data.plan?.line ?? data.plan?.message}
            </footer>
          </>
        )}
      </div>
    </div>
  );
}

export default HqView;
