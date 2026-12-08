import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import HqPrices from "./HqPrices";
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

function dateLabel(yyyyMmDd) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(yyyyMmDd || "");
  if (!m) return yyyyMmDd || "";
  return `${MONTH_NAMES[parseInt(m[2], 10) - 1]} ${parseInt(m[3], 10)}, ${m[1]}`;
}

function num(n) {
  return typeof n === "number" ? n.toLocaleString("en-CA") : n;
}

function pct(n) {
  return typeof n === "number" ? n.toFixed(1) : n;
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

const PRODUCT_SUBS = {
  Pulse: "Your catalogue, kept complete and fresh",
  Shelf: "Your prices, set by your rules",
  Backoffice: "The back-office work, handled",
};

function NotRunningCard({ panel }) {
  if (!panel) return null;
  return (
    <section className="hq-card">
      <h2>{panel.product}</h2>
      <p className="hq-card__sub">{PRODUCT_SUBS[panel.product] ?? ""}</p>
      <p className="hq-card__empty">{panel.message}</p>
    </section>
  );
}

/* A measured panel renders a dated ProductOutcomeSnapshot: the figures
   are Pulse/Shelf's own measurements, always shown with the date they
   were measured -- never as if they were live. */
function PulseCard({ panel }) {
  const [showDetail, setShowDetail] = useState(false);
  if (!panel) return null;
  if (panel.status !== "measured") return <NotRunningCard panel={panel} />;
  const m = panel.metrics || {};
  /* The estate publisher posts the overlay spellings (matched_pct /
     products_total); the original overlay snapshot used
     pulse_matched_pct / products. Read both, the spec spelling
     first -- the same both-spellings rule as Shelf outcomes. */
  const matchedPct = m.pulse_matched_pct ?? m.matched_pct;
  const productCount = m.products ?? m.products_total;
  const games = Array.isArray(m.completeness_by_game) ? m.completeness_by_game : [];
  return (
    <section className="hq-card">
      <h2>Pulse</h2>
      <p className="hq-card__sub">{PRODUCT_SUBS.Pulse}</p>
      {m.priced_pct != null && (
        <p className="hq-card__line">
          <strong>{pct(m.priced_pct)}%</strong> of your catalogue is priced
          {m.priced_count != null && m.catalogue_total != null &&
            ` (${num(m.priced_count)} of ${num(m.catalogue_total)} cards)`}
        </p>
      )}
      {m.verified_within_7d_pct != null && (
        <p className="hq-card__line">
          <strong>{pct(m.verified_within_7d_pct)}%</strong> of priced cards were
          verified in the last 7 days
        </p>
      )}
      {matchedPct != null && (
        <p className="hq-card__line">
          <strong>{pct(matchedPct)}%</strong> of your products are
          matched in Pulse
          {productCount != null && ` (${num(productCount)} products)`}
        </p>
      )}
      <p className="hq-card__asof">Measured {dateLabel(panel.as_of)}</p>
      <>
        <button
          type="button"
          className="hq-card__toggle"
          onClick={() => setShowDetail((v) => !v)}
        >
          {showDetail ? "Hide catalogue detail" : "See catalogue detail"}
        </button>
        {showDetail && (
          <div>
            {m.not_verified_over_14d_count != null && (
              <p className="hq-card__line">
                {num(m.not_verified_over_14d_count)} cards haven't been
                verified in over two weeks -- Pulse is working through
                them.
              </p>
            )}
            {games.length > 0 ? (
              <ul className="hq-trend">
                {games.map((g) => (
                  <li key={g.game}>
                    <span>{g.game}</span>
                    <span>{pct(g.pct)}% in the catalogue, with photo</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="hq-card__line">
                Completeness by game isn't part of this measurement yet.
              </p>
            )}
          </div>
        )}
      </>
    </section>
  );
}

function ShelfCard({ panel, onPrices }) {
  if (!panel) return null;
  if (panel.status !== "measured") return <NotRunningCard panel={panel} />;
  const m = panel.metrics || {};
  return (
    <section className="hq-card">
      <h2>Shelf</h2>
      <p className="hq-card__sub">{PRODUCT_SUBS.Shelf}</p>
      {m.ready_to_sell_pct != null && (
        <p className="hq-card__line">
          <strong>{pct(m.ready_to_sell_pct)}%</strong> of your products are
          ready to sell
          {m.priced_count != null && m.catalogue_products != null &&
            ` (${num(m.priced_count)} of ${num(m.catalogue_products)} priced)`}
        </p>
      )}
      {m.prices_changed_in_latest_run != null && (
        <p className="hq-card__line">
          <strong>{num(m.prices_changed_in_latest_run)}</strong> prices
          updated in the latest pricing run
        </p>
      )}
      {m.held_count != null && m.held_count > 0 && (
        <p className="hq-card__line">
          {num(m.held_count)} products held from repricing in the latest
          run, so nothing was priced off the wrong card
        </p>
      )}
      <p className="hq-card__asof">Measured {dateLabel(panel.as_of)}</p>
      {onPrices && (
        <button type="button" className="hq-card__toggle" onClick={onPrices}>
          Manage your pricing policy
        </button>
      )}
    </section>
  );
}

function HqView() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // The loaded payload and any load failure are keyed to the shop they
  // were fetched for: when the requested shop changes, neither counts as
  // current, so the view falls back to the loading state instead of
  // leaving the previous store's glance on screen.
  const [payload, setPayload] = useState(null);
  const [failure, setFailure] = useState(null);
  const [view, setView] = useState("glance");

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
        if (!cancelled) setPayload({ shop, body });
      })
      .catch(() => {
        if (!cancelled) {
          setFailure({
            shop,
            message: "Couldn't load your morning glance. Try again in a moment.",
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [navigate, shop]);

  const data = payload && payload.shop === shop ? payload.body : null;
  const error = !data && failure && failure.shop === shop ? failure.message : null;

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
                value={shop ?? data.store ?? ""}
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
            <nav className="hq-tabs" aria-label="HQ views">
              <button
                type="button"
                className={
                  "hq-tabs__btn" + (view === "glance" ? " hq-tabs__btn--on" : "")
                }
                onClick={() => setView("glance")}
              >
                Morning glance
              </button>
              <button
                type="button"
                className={
                  "hq-tabs__btn" + (view === "prices" ? " hq-tabs__btn--on" : "")
                }
                onClick={() => setView("prices")}
              >
                Prices
              </button>
            </nav>
            {view === "prices" ? (
              <HqPrices
                shop={data.store}
                shelfRunning={data.products?.shelf?.status === "measured"}
                shelfPanel={data.products?.shelf}
                pulsePanel={data.products?.pulse}
              />
            ) : (
              <>
                {data.attention && (
                  <p className="hq-attention">{data.attention.text}</p>
                )}
                <div className="hq-grid">
                  <ShopperCard panel={data.products?.shopper} />
                  <PulseCard panel={data.products?.pulse} />
                  <ShelfCard
                    panel={data.products?.shelf}
                    onPrices={() => setView("prices")}
                  />
                  <NotRunningCard panel={data.products?.backoffice} />
                </div>
                <footer className="hq-plan">
                  {data.plan?.line ?? data.plan?.message}
                </footer>
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default HqView;
