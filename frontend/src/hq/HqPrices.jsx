import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  BuylistEditor,
  BuylistPreview,
  PolicyHome,
  PreviewSections,
  PricingEditor,
  buildBuylistCandidate,
  buildPricingCandidate,
  seedBuylistForm,
  seedPricingForm,
  validateBuylistForm,
  validatePricingForm,
} from "./PolicyEditor";

const API_URL = import.meta.env.VITE_API_URL ?? "";

const KIND_LABELS = {
  dry_run: "Preview",
  apply: "Apply",
  reapply: "Re-apply",
};

const PENDING_LINES = {
  dry_run: "Running your preview…",
  apply: "Applying your policy…",
  reapply: "Re-applying the earlier version…",
};

function dateTimeLabel(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-CA", {
    year: "numeric",
    month: "long",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function isPlainObject(v) {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

const MONTH_NAMES = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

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

/* The estate's preview, rendered as posted (policy API contract
   section 4): counts, holds by reason, price bands, largest movers,
   catalogue value. The figures are owner terms by construction on
   the estate side; this component renders them, never recomputes. */
function Preview({ preview }) {
  if (!isPlainObject(preview)) return null;
  const counts = isPlainObject(preview.counts) ? preview.counts : null;
  const holds = isPlainObject(preview.holds_by_reason)
    ? Object.entries(preview.holds_by_reason)
    : [];
  const bands = Array.isArray(preview.bands) ? preview.bands : [];
  const movers = isPlainObject(preview.largest_movers)
    ? preview.largest_movers
    : null;
  const value = isPlainObject(preview.catalogue_value)
    ? preview.catalogue_value
    : null;

  const countBits = [];
  if (counts) {
    const bits = [
      ["products", "products"],
      ["priced", "priced"],
      ["held", "held"],
      ["moved_up", "moved up"],
      ["moved_down", "moved down"],
      ["unchanged", "unchanged"],
      ["newly_priced", "newly priced"],
      ["newly_held", "newly held"],
      ["above_band", "above the approval band"],
    ];
    for (const [key, label] of bits) {
      if (counts[key] != null) countBits.push(`${counts[key]} ${label}`);
    }
  }

  return (
    <div className="hq-preview">
      {preview.facts_warning && (
        <p className="hq-preview__warn">{preview.facts_warning}</p>
      )}
      {countBits.length > 0 && (
        <p className="hq-card__line">{countBits.join(" · ")}</p>
      )}
      {holds.length > 0 && (
        <ul className="hq-trend">
          {holds.map(([reason, n]) => (
            <li key={reason}>
              <span>Held — {reason.replaceAll("_", " ")}</span>
              <span>{n}</span>
            </li>
          ))}
        </ul>
      )}
      {bands.length > 0 && (
        <ul className="hq-trend">
          {bands.map((b) => (
            <li key={b.band}>
              <span>Market {b.band}</span>
              <span>
                {b.moved} moved ({b.moved_up} up, {b.moved_down} down)
                {b.value_delta != null && ` · value ${b.value_delta}`}
              </span>
            </li>
          ))}
        </ul>
      )}
      {movers &&
        ["by_pct", "by_dollars"].map((which) =>
          Array.isArray(movers[which]) && movers[which].length > 0 ? (
            <ul className="hq-trend" key={which}>
              {movers[which].map((m) => (
                <li key={`${which}-${m.store_product_id ?? m.name}`}>
                  <span>{m.name}</span>
                  <span>
                    {m.from} → {m.to}
                    {which === "by_pct" && m.pct_change != null
                      ? ` (${m.pct_change}%)`
                      : m.dollar_change != null
                        ? ` (${m.dollar_change})`
                        : ""}
                  </span>
                </li>
              ))}
            </ul>
          ) : null,
        )}
      {value && (
        <p className="hq-card__line">
          Catalogue value {value.before} → <strong>{value.after}</strong>
          {value.movement != null && ` (${value.movement})`}
          {value.currency ? ` ${value.currency}` : ""}
        </p>
      )}
      {preview.facts_as_of && (
        <p className="hq-card__asof">
          Based on market facts as of {preview.facts_as_of}
          {preview.facts_past_freshness_bar != null &&
            ` · ${preview.facts_past_freshness_bar} past the freshness bar`}
        </p>
      )}
      <PreviewSections preview={preview} />
    </div>
  );
}

function RawDetails({ label, value }) {
  if (value == null) return null;
  return (
    <details className="hq-raw">
      <summary>{label}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}

/* One intent and, once the estate has posted it, its outcome. The
   result payload is rendered as posted: the preview shape above for
   dry-runs, the version + run receipt for applies, the error detail
   for failures -- and the full payload one tap away, verbatim. */
function IntentCard({ intent }) {
  const family = intent.family === "buylist" ? "buylist" : "pricing";
  const result = isPlainObject(intent.result) ? intent.result : null;
  const preview = result
    ? isPlainObject(result.preview)
      ? result.preview
      : isPlainObject(result.counts)
        ? result
        : null
    : null;
  const run = result && isPlainObject(result.run) ? result.run : null;
  const errorText = result
    ? isPlainObject(result.error)
      ? result.error.message || null
      : typeof result.error === "string"
        ? result.error
        : null
    : null;

  return (
    <section className="hq-card hq-intent">
      <div className="hq-intent__head">
        <h3>
          {KIND_LABELS[intent.kind] ?? intent.kind}{" "}
          <span className="hq-pill">{family === "buylist" ? "Buylist" : "Pricing"}</span>
        </h3>
        <span className={`hq-pill hq-pill--${intent.status}`}>
          {intent.status === "pending"
            ? "Running"
            : intent.status === "completed"
              ? "Done"
              : "Failed"}
        </span>
      </div>
      <p className="hq-card__sub">
        By {intent.author} · {dateTimeLabel(intent.created_at)}
        {intent.resolved_at &&
          ` · finished ${dateTimeLabel(intent.resolved_at)}`}
      </p>
      {intent.change_note && (
        <p className="hq-card__line">“{intent.change_note}”</p>
      )}

      {intent.status === "pending" && (
        <p className="hq-card__line hq-intent__pending">
          {PENDING_LINES[intent.kind] ?? "Working on it…"} Your store's
          pricing service picks these up in turn — this page updates on
          its own when the result lands.
        </p>
      )}

      {intent.status === "failed" && (
        <p className="hq-card__line hq-intent__failed">
          {errorText ||
            "This didn't go through — the detail your pricing service sent back is below."}
        </p>
      )}

      {intent.status === "completed" && result?.version != null && (
        <p className="hq-card__line">
          {family === "buylist" ? (
            <>
              Your store's buylist is now on{" "}
              <strong>version {result.version}</strong>
            </>
          ) : (
            <>
              Your store is now on{" "}
              <strong>policy version {result.version}</strong>
            </>
          )}
          {result.from_version != null &&
            ` (was version ${result.from_version})`}
          .
        </p>
      )}
      {run && (
        <p className="hq-card__line">
          Pricing run: {run.products} products, {run.decisions} decisions
          {isPlainObject(run.holds_by_reason) &&
            Object.keys(run.holds_by_reason).length > 0 &&
            ` · held: ${Object.entries(run.holds_by_reason)
              .map(([r, n]) => `${n} ${r.replaceAll("_", " ")}`)
              .join(", ")}`}
        </p>
      )}
      {preview &&
        (family === "buylist" ? (
          <BuylistPreview preview={preview} />
        ) : (
          <Preview preview={preview} />
        ))}

      <RawDetails label="Policy for this request" value={intent.candidate} />
      <RawDetails label="Full result, as sent back" value={intent.result} />
    </section>
  );
}

const HOLDS_DISPLAY_CAP = 25;

/* Shelf outcomes: the newest Shelf snapshot for this store, rendered
   as published. The estate posts these figures through the snapshot
   ingest after a pricing run; this section renders the keys that are
   present, omits the ones that are not, and computes nothing. Two key
   spellings predate the field spec -- catalogue_products for
   products_total, prices_changed_in_latest_run for
   prices_changed_count -- so both spellings are read, the spec
   spelling first. With no snapshot the section is the honest
   not-running state, like every HQ panel. */
function ShelfOutcomes({ panel }) {
  if (!panel) return null;
  if (panel.status !== "measured") {
    return (
      <section className="hq-card hq-shelf-outcomes">
        <h2>Shelf outcomes</h2>
        <p className="hq-card__sub">Your prices, set by your rules</p>
        <p className="hq-card__empty">{panel.message}</p>
      </section>
    );
  }
  const m = isPlainObject(panel.metrics) ? panel.metrics : {};
  const productsTotal = m.products_total ?? m.catalogue_products;
  const pricesChanged = m.prices_changed_count ?? m.prices_changed_in_latest_run;
  const holds = Array.isArray(m.holds) ? m.holds : [];
  const shownHolds = holds.slice(0, HOLDS_DISPLAY_CAP);
  return (
    <section className="hq-card hq-shelf-outcomes">
      <h2>Shelf outcomes</h2>
      <p className="hq-card__sub">Your prices, set by your rules</p>
      {m.policy_version != null && (
        <p className="hq-card__line">
          Running <strong>policy version {m.policy_version}</strong>
          {m.policy_rule ? ` — ${m.policy_rule}` : ""}
        </p>
      )}
      {m.policy_version == null && m.policy_rule && (
        <p className="hq-card__line">Pricing rule: {m.policy_rule}</p>
      )}
      {m.ready_to_sell_pct != null && (
        <p className="hq-card__line">
          <strong>{pct(m.ready_to_sell_pct)}%</strong> of your products are
          ready to sell
          {m.priced_count != null && productsTotal != null &&
            ` (${num(m.priced_count)} of ${num(productsTotal)} priced)`}
        </p>
      )}
      {pricesChanged != null && (
        <p className="hq-card__line">
          <strong>{num(pricesChanged)}</strong> prices updated in the
          latest pricing run
        </p>
      )}
      {m.held_count != null && m.held_count > 0 && (
        <p className="hq-card__line">
          {num(m.held_count)} products held from repricing in the latest
          run, so nothing was priced off the wrong card
        </p>
      )}
      {m.held_count === 0 && (
        <p className="hq-card__line">
          No products were held from repricing in the latest run
        </p>
      )}
      {m.last_run_at && (
        <p className="hq-card__line">
          Latest pricing run: {dateTimeLabel(m.last_run_at)}
        </p>
      )}
      {holds.length > 0 && (
        <>
          <h3>Held products</h3>
          <ul className="hq-trend">
            {shownHolds.map((h, i) => (
              <li key={i}>
                <span>{isPlainObject(h) ? h.item : String(h)}</span>
                <span>{isPlainObject(h) ? h.reason : ""}</span>
              </li>
            ))}
          </ul>
          {holds.length > shownHolds.length && (
            <p className="hq-card__line">
              and {num(holds.length - shownHolds.length)} more
            </p>
          )}
        </>
      )}
      <p className="hq-card__asof">Measured {dateLabel(panel.as_of)}</p>
    </section>
  );
}

const PENDING_COUNT_LINE =
  "We're still learning to count this one — no estimate shown.";

/* Pricing coverage: why some catalogue cards have no price yet. The
   score is the share of trust-eligible cards that are priced --
   eligible means the printing can be priced with confidence: a
   market source exists for it AND its exact variant is matched.
   Printings no source has ever priced, and printings whose market
   price is seen but not yet matched to the exact variant, both sit
   outside the score entirely, each in its own section; they are not
   failures inside it. Every figure
   comes from this store's newest Pulse snapshot, rendered as
   published with its date. Until the snapshot carries the
   no-market-source count, no percentage score is shown at all: the
   priced count stands plainly, and the score lights up when the
   enriched snapshot lands. Held price moves belong to the
   re-check story -- the gate holds candidate moves on cards that
   are already priced, which keep their last verified price -- never
   to the unpriced count. The foot splits the work the way the owner
   experiences it: sourcing and re-checking are Verity's, and the
   only part that can need the owner is their own store's held
   products (the Shelf snapshot). */
function PricingCoverage({ pulsePanel, shelfPanel }) {
  const pm =
    pulsePanel?.status === "measured" && isPlainObject(pulsePanel.metrics)
      ? pulsePanel.metrics
      : null;
  const pricedCount =
    typeof pm?.priced_count === "number" ? pm.priced_count : null;
  const catalogueTotal =
    typeof pm?.catalogue_total === "number" ? pm.catalogue_total : null;
  const noMarket =
    typeof pm?.unpriced_no_market_count === "number"
      ? pm.unpriced_no_market_count
      : null;
  const variantUnmatched =
    typeof pm?.unpriced_variant_unmatched_count === "number"
      ? pm.unpriced_variant_unmatched_count
      : null;
  const eligible =
    noMarket !== null && catalogueTotal !== null
      ? catalogueTotal - noMarket - (variantUnmatched ?? 0)
      : null;
  const scorePct =
    eligible !== null && eligible > 0 && pricedCount !== null
      ? (pricedCount / eligible) * 100
      : null;

  const stale = pm?.not_verified_over_14d_count;
  const gateHeld = pm?.gate_moves_held;
  const gateConfirmed = pm?.gate_moves_confirmed;
  const gateCounted =
    typeof gateHeld === "number" || typeof gateConfirmed === "number";
  let gateCounts = "";
  if (typeof gateHeld === "number") {
    gateCounts += ` ${num(gateHeld)} price moves are being re-checked right now`;
  }
  if (typeof gateConfirmed === "number") {
    gateCounts += `${typeof gateHeld === "number" ? "; " : " "}${num(gateConfirmed)} checked out and landed`;
  }
  if (gateCounts) gateCounts += ".";

  const sm =
    shelfPanel?.status === "measured" && isPlainObject(shelfPanel.metrics)
      ? shelfPanel.metrics
      : null;
  const shelfHolds = sm && Array.isArray(sm.holds) ? sm.holds : [];
  const heldCount = sm?.held_count;
  const hasHolds =
    (typeof heldCount === "number" && heldCount > 0) ||
    shelfHolds.length > 0;
  const shownShelfHolds = shelfHolds.slice(0, HOLDS_DISPLAY_CAP);

  return (
    <section className="hq-card hq-coverage">
      <h2>Why isn't everything priced?</h2>
      <p className="hq-card__sub">
        The cards still waiting for a price — and whose job each one is
      </p>
      {scorePct !== null ? (
        <>
          <p className="hq-card__line">
            <strong>{pct(scorePct)}%</strong> of cards that can be
            priced with confidence are priced ({num(pricedCount)} of{' '}
            {num(eligible)})
          </p>
          <p className="hq-card__asof">
            That's {num(pricedCount)} of all {num(catalogueTotal)} known
            printings.
          </p>
        </>
      ) : pricedCount !== null ? (
        <p className="hq-card__line">
          <strong>{num(pricedCount)}</strong> cards priced
        </p>
      ) : (
        <p className="hq-card__empty">
          {pulsePanel?.status === "measured"
            ? "This measurement doesn't include catalogue pricing counts yet — when it does, they'll appear here with the date they were taken. Nothing here is borrowed from another store."
            : (pulsePanel?.message ??
              "Catalogue pricing hasn't been measured for your store yet.")}
        </p>
      )}
      <h3>No market source yet</h3>
      {noMarket !== null ? (
        <p className="hq-card__line">
          <strong>{num(noMarket)}</strong> known printings have no
          market source yet — no source we read has ever priced them, so
          there's nothing to price them from. They sit outside the score
          above, not as a failure inside it.
        </p>
      ) : (
        <p className="hq-card__line">{PENDING_COUNT_LINE}</p>
      )}
      {noMarket !== null && (
        <>
          <h3>Not matched to the exact variant yet</h3>
          {variantUnmatched !== null ? (
            <p className="hq-card__line">
              <strong>{num(variantUnmatched)}</strong> cards where we
              can see a market price but haven't matched it to the exact
              variant yet — pricing the wrong variant would misprice
              the card, so these wait for matching. They sit outside the
              score above too.
            </p>
          ) : (
            <p className="hq-card__line">{PENDING_COUNT_LINE}</p>
          )}
        </>
      )}
      {(typeof stale === "number" || gateCounted) && (
        <>
          <h3>Priced, but being re-checked</h3>
          {typeof stale === "number" && (
            <p className="hq-card__line">
              <strong>{num(stale)}</strong> priced cards haven't been
              verified in over two weeks. They're priced at their last
              verified price.
            </p>
          )}
          <p className="hq-card__line">
            New prices that jump are held and re-checked before they
            land — most turn out to be a foil and a non-foil mixed up.
            {gateCounts}
          </p>
        </>
      )}
      {pulsePanel?.status === "measured" && pulsePanel.as_of && (
        <p className="hq-card__asof">Measured {dateLabel(pulsePanel.as_of)}</p>
      )}
      <h3>Verity is on it</h3>
      <p className="hq-card__line">
        Finding market sources for the printings nobody prices yet, and
        re-checking held price moves before they land — that's Verity's
        work, and it needs nothing from you.
      </p>
      <h3>Needs you</h3>
      {hasHolds ? (
        <>
          {typeof heldCount === "number" && heldCount > 0 && (
            <p className="hq-card__line">
              {num(heldCount)} products in your store are held from
              repricing:
            </p>
          )}
          {shelfHolds.length > 0 && (
            <>
              <ul className="hq-trend">
                {shownShelfHolds.map((h, i) => (
                  <li key={i}>
                    <span>{isPlainObject(h) ? h.item : String(h)}</span>
                    <span>{isPlainObject(h) ? h.reason : ""}</span>
                  </li>
                ))}
              </ul>
              {shelfHolds.length > shownShelfHolds.length && (
                <p className="hq-card__line">
                  and {num(shelfHolds.length - shownShelfHolds.length)} more
                </p>
              )}
            </>
          )}
          <p className="hq-card__line">
            For any of these, you can pin your own price in{" "}
            <a href="#hq-policy-editor">your pricing policy</a>, or leave
            it held — a held card stays at its current price rather than
            being priced off the wrong card.
          </p>
        </>
      ) : (
        <p className="hq-card__line">Nothing needs you right now.</p>
      )}
    </section>
  );
}

/* Verity HQ -- Prices: the owner policy channel. The page records
   intents (dry-run / apply / re-apply) for the store, per policy
   family, and polls for the estate's outcomes; it holds no
   connection to the estate and computes nothing about prices
   itself. The editor is field-by-field (PolicyEditor.jsx): it
   seeds from the estate publisher's latest posted policy state
   (the policy_state endpoint), falling back to the store's own
   intent history, and every change travels the mandatory flow --
   edit, dry-run preview, apply behind a confirm, re-apply to roll
   back. The estate validates each candidate against the contract
   and refuses anything it cannot run, in the open. */
function HqPrices({ shop, shelfRunning, shelfPanel, pulsePanel }) {
  const navigate = useNavigate();
  const [intents, setIntents] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [policyState, setPolicyState] = useState(null);
  const [stateLoaded, setStateLoaded] = useState(false);
  const [family, setFamily] = useState("pricing");
  const [pricingForm, setPricingForm] = useState(null);
  const [buylistForm, setBuylistForm] = useState(null);
  const [notes, setNotes] = useState({ pricing: "", buylist: "" });
  const [formErrors, setFormErrors] = useState([]);
  const [formError, setFormError] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [confirmingApply, setConfirmingApply] = useState(null);
  const touchedRef = useRef({ pricing: false, buylist: false });
  const seededRef = useRef({ pricing: false, buylist: false });

  const loadIntents = useCallback(async () => {
    const qs = shop ? `?shop=${encodeURIComponent(shop)}` : "";
    const res = await fetch(
      `${API_URL}/api/cost/hq/policy_intents/mine/${qs}`,
      { credentials: "include" },
    );
    if (res.status === 401 || res.status === 403) {
      navigate("/");
      return null;
    }
    if (!res.ok) throw new Error(`intents ${res.status}`);
    const body = await res.json();
    return Array.isArray(body.intents) ? body.intents : [];
  }, [navigate, shop]);

  const loadState = useCallback(async () => {
    const qs = shop ? `?shop=${encodeURIComponent(shop)}` : "";
    const res = await fetch(`${API_URL}/api/cost/hq/policy_state/${qs}`, {
      credentials: "include",
    });
    if (res.status === 401 || res.status === 403) {
      navigate("/");
      return null;
    }
    if (!res.ok) throw new Error(`policy_state ${res.status}`);
    return res.json();
  }, [navigate, shop]);

  useEffect(() => {
    let cancelled = false;
    loadIntents()
      .then((list) => {
        if (cancelled || list === null) return;
        setIntents(list);
        setLoadError(null);
      })
      .catch(() => {
        if (!cancelled) {
          setLoadError("Couldn't load your pricing requests. Try again in a moment.");
        }
      });
    loadState()
      .then((state) => {
        if (cancelled || state === null) return;
        setPolicyState(state);
        setStateLoaded(true);
      })
      .catch(() => {
        if (!cancelled) setStateLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, [loadIntents, loadState]);

  const hasPending = (intents ?? []).some((i) => i.status === "pending");
  useEffect(() => {
    if (!hasPending) return undefined;
    const timer = setInterval(() => {
      loadIntents()
        .then((list) => {
          if (list !== null) setIntents(list);
        })
        .catch(() => {});
      loadState()
        .then((state) => {
          if (state !== null) setPolicyState(state);
        })
        .catch(() => {});
    }, 4000);
    return () => clearInterval(timer);
  }, [hasPending, loadIntents, loadState]);

  /* Seeding: the posted policy state first, HQ's own intent history
   * as the fallback (contract section 10). A family is seeded once,
   * and never over the owner's own edits. */
  useEffect(() => {
    if (intents === null || !stateLoaded) return;
    const families = isPlainObject(policyState?.families)
      ? policyState.families
      : null;
    const intentBody = (fam) => {
      const hit = intents.find(
        (i) =>
          (i.family ?? "pricing") === fam &&
          (i.kind === "dry_run" || i.kind === "apply") &&
          isPlainObject(i.candidate),
      );
      return hit ? hit.candidate : null;
    };
    if (!seededRef.current.pricing && !touchedRef.current.pricing) {
      seededRef.current.pricing = true;
      const posted = families?.pricing?.current?.body;
      setPricingForm(seedPricingForm(posted ?? intentBody("pricing")));
    }
    if (!seededRef.current.buylist && !touchedRef.current.buylist) {
      seededRef.current.buylist = true;
      const posted = families?.buylist?.current?.body;
      setBuylistForm(seedBuylistForm(posted ?? intentBody("buylist")));
    }
  }, [intents, policyState, stateLoaded]);

  const createIntent = async (kind, candidate, changeNote, fam) => {
    setSubmitting(true);
    setFormError(null);
    try {
      const qs = shop ? `?shop=${encodeURIComponent(shop)}` : "";
      const res = await fetch(`${API_URL}/api/cost/hq/policy_intents/${qs}`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind,
          family: fam,
          change_note: changeNote,
          candidate,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(body.error || `Request failed (${res.status})`);
      }
      setConfirmingApply(null);
      const list = await loadIntents();
      if (list !== null) setIntents(list);
    } catch (err) {
      setFormError(err.message || "Couldn't record that request.");
    } finally {
      setSubmitting(false);
    }
  };

  const buildAndValidate = (fam) => {
    if (fam === "pricing") {
      const errors = validatePricingForm(pricingForm);
      setFormErrors(errors);
      if (errors.length) return null;
      return buildPricingCandidate(pricingForm);
    }
    const errors = validateBuylistForm(buylistForm);
    setFormErrors(errors);
    if (errors.length) return null;
    return buildBuylistCandidate(buylistForm);
  };

  const onDryRun = () => {
    const candidate = buildAndValidate(family);
    if (candidate) createIntent("dry_run", candidate, notes[family], family);
  };

  const onApply = () => {
    const candidate = buildAndValidate(family);
    if (candidate) createIntent("apply", candidate, notes[family], family);
  };

  const onReapply = (version, note) => {
    createIntent("reapply", { version }, note, family);
  };

  const knownVersionsFor = (fam) => [
    ...new Set(
      (intents ?? [])
        .filter(
          (i) =>
            (i.family ?? "pricing") === fam &&
            i.status === "completed" &&
            isPlainObject(i.result),
        )
        .map((i) => i.result.version)
        .filter((v) => typeof v === "number"),
    ),
  ].sort((a, b) => b - a);

  const currentVersionFor = (fam) => {
    const hit = (intents ?? []).find(
      (i) =>
        (i.family ?? "pricing") === fam &&
        i.status === "completed" &&
        (i.kind === "apply" || i.kind === "reapply") &&
        isPlainObject(i.result) &&
        typeof i.result.version === "number",
    );
    return hit ? hit.result.version : null;
  };

  const families = isPlainObject(policyState?.families)
    ? policyState.families
    : null;
  const activeForm = family === "pricing" ? pricingForm : buylistForm;

  return (
    <div className="hq-prices">
      <p className="hq-prices__intro">
        Your pricing policy is the set of rules your store's prices are
        set by. Preview a change first — a preview runs the rules
        against your catalogue and changes nothing — then apply it when
        it looks right. Re-applying an earlier version is the rollback:
        it lands as a new version, and history is never rewritten.
      </p>
      {!shelfRunning && (
        <p className="hq-attention">
          Shelf isn't setting prices for this store yet — requests you
          record here will wait until it is.
        </p>
      )}
      <ShelfOutcomes panel={shelfPanel} />
      <PricingCoverage pulsePanel={pulsePanel} shelfPanel={shelfPanel} />

      <section className="hq-card hq-editor" id="hq-policy-editor">
        <h2>Your policy</h2>
        <p className="hq-card__sub">
          The rules your prices are set by — and what you pay for
          cards. Change a field, preview what it does, then apply.
          Anything marked “Verity recommends” is Verity's best guess,
          shown until you make it your own.
        </p>
        <div className="hq-tabs" role="tablist" aria-label="Policy family">
          {[
            ["pricing", "Pricing rules"],
            ["buylist", "Buylist"],
          ].map(([fam, label]) => (
            <button
              key={fam}
              type="button"
              role="tab"
              aria-selected={family === fam}
              className={`hq-tabs__btn${family === fam ? " hq-tabs__btn--on" : ""}`}
              onClick={() => {
                setFamily(fam);
                setFormErrors([]);
                setFormError(null);
                setConfirmingApply(null);
              }}
            >
              {label}
            </button>
          ))}
        </div>

        <PolicyHome
          family={family}
          familyState={families?.[family] ?? null}
          stateAsOf={policyState?.as_of ? dateLabel(policyState.as_of) : null}
          fallbackCurrent={currentVersionFor(family)}
          fallbackVersions={knownVersionsFor(family)}
          onReapply={onReapply}
          submitting={submitting}
        />

        {activeForm === null ? (
          <p className="hq__loading">Loading your policy…</p>
        ) : family === "pricing" ? (
          <PricingEditor
            form={pricingForm}
            setForm={(updater) => {
              touchedRef.current.pricing = true;
              setPricingForm(updater);
            }}
          />
        ) : (
          <BuylistEditor
            form={buylistForm}
            setForm={(updater) => {
              touchedRef.current.buylist = true;
              setBuylistForm(updater);
            }}
          />
        )}

        <label className="hq-editor__note">
          Note for this change{" "}
          <input
            type="text"
            value={notes[family]}
            onChange={(e) =>
              setNotes((n) => ({ ...n, [family]: e.target.value }))
            }
            placeholder="Why you're making it — kept with the version"
          />
        </label>
        {formErrors.length > 0 && (
          <ul className="hq__errorlist">
            {formErrors.map((e, i) => (
              <li key={i}>{e}</li>
            ))}
          </ul>
        )}
        {formError && <p className="hq__error">{formError}</p>}
        <div className="hq-editor__actions">
          <button
            type="button"
            className="hq-btn"
            disabled={submitting || activeForm === null}
            onClick={onDryRun}
          >
            Preview this policy
          </button>
          {confirmingApply !== family ? (
            <button
              type="button"
              className="hq-btn hq-btn--apply"
              disabled={submitting || activeForm === null}
              onClick={() => {
                if (buildAndValidate(family)) setConfirmingApply(family);
              }}
            >
              Apply this policy
            </button>
          ) : (
            <span className="hq-editor__confirm">
              {family === "buylist"
                ? "Applying writes this buylist as your store's new version. "
                : "Applying sets live prices under this policy. "}
              <button
                type="button"
                className="hq-btn hq-btn--apply"
                disabled={submitting}
                onClick={onApply}
              >
                Confirm apply
              </button>{" "}
              <button
                type="button"
                className="hq-btn"
                disabled={submitting}
                onClick={() => setConfirmingApply(null)}
              >
                Cancel
              </button>
            </span>
          )}
        </div>
      </section>

      <h2 className="hq-prices__listhead">Your requests</h2>
      {loadError && <p className="hq__error">{loadError}</p>}
      {intents === null && !loadError && (
        <p className="hq__loading">Loading your pricing requests…</p>
      )}
      {intents !== null && intents.length === 0 && (
        <p className="hq-card__line">
          Nothing yet — your first preview will appear here.
        </p>
      )}
      <div className="hq-intents">
        {(intents ?? []).map((intent) => (
          <IntentCard key={intent.id} intent={intent} />
        ))}
      </div>
    </div>
  );
}

export default HqPrices;
