import { useState } from "react";
import {
  BUYLIST_CONDITIONS,
  BUYLIST_SEED_BODY,
  GOVERNANCE_SEED,
  PROVENANCE_CONFIRMED,
  PROVENANCE_RECOMMENDED,
  REFERENCE_STANDING,
  STOCK_BEHAVIOUR_SEED,
  TRANSFORM_STANDING,
} from "./policyDefaults";

/* The field-by-field policy editor (owner policy editor scope
 * section 6.1), over the policy-intent channel: the owner edits
 * fields, previews the candidate through a dry-run intent, and
 * applies it behind a confirm -- the estate validates, versions and
 * runs it. This module holds the form model (seed a form from a
 * policy body, build the candidate body back, validate it against
 * the contract's ranges client-side) and the editor sections for
 * both families. HqPrices.jsx owns the page, the intent channel and
 * the policy home; the preview renderers for the v2 sections live
 * here too.
 *
 * Defaults discipline (contract section 9.1): a field the store's
 * current body does not set is shown at its recommended (or
 * standing) default, VISIBLY MARKED "Verity recommends", and is
 * only written into a candidate when the owner takes it up --
 * editing the field, or switching its section into the policy.
 * An unmarked value is the owner's own, from his current policy.
 * Invariant keys (variant binding, the price gate, never-$0,
 * hold-never-guess) are never emitted and never surfaced: they are
 * not policy, and the candidate builders below construct bodies
 * field by field from the editor's own vocabulary, so no stray key
 * from a seed body can ride along.
 */

export function isPlainObject(v) {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

const str = (v) => (v == null ? "" : String(v));

/* A form field: the text the input shows, and whether the value is
 * the owner's (set in his current body, or taken up by an edit) --
 * unset fields show a recommendation and are not emitted. */
function fld(value, isSet) {
  return { value: str(value), isSet: !!isSet };
}

export function RecMark() {
  return <span className="hq-rec">Verity recommends</span>;
}

export function ConfirmedMark() {
  return <span className="hq-confirmed">Confirmed</span>;
}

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

/* ------------------------------------------------------------------ */
/* Pricing form model                                                  */
/* ------------------------------------------------------------------ */

function bandToForm(b) {
  return { max: str(b?.max), pct: str(b?.pct ?? "0"), adder: str(b?.adder ?? "0") };
}

function transformToForm(t) {
  const bands =
    Array.isArray(t?.bands) && t.bands.length
      ? t.bands.map(bandToForm)
      : TRANSFORM_STANDING.bands.map(bandToForm);
  return { bands, rounding: t?.rounding ?? TRANSFORM_STANDING.rounding };
}

function scopeSignature(scope) {
  if (!isPlainObject(scope)) return "";
  return [
    scope.level || "",
    scope.game || "",
    scope.set_code || "",
    scope.store_product_id || "",
    scope.product_class || "",
  ].join("|");
}

function isStorePlainRule(rule) {
  return (
    isPlainObject(rule) &&
    isPlainObject(rule.scope) &&
    rule.scope.level === "store" &&
    !rule.scope.product_class
  );
}

function ruleToForm(rule) {
  const scope = isPlainObject(rule?.scope) ? rule.scope : { level: "game" };
  return {
    scope: {
      level: scope.level ?? "game",
      game: str(scope.game),
      set_code: str(scope.set_code),
      store_product_id: str(scope.store_product_id),
      product_class: str(scope.product_class),
    },
    hasTransform: isPlainObject(rule?.transform),
    transform: transformToForm(rule?.transform),
    floor: fld(rule?.floor, rule?.floor != null),
    ceiling: fld(rule?.ceiling, rule?.ceiling != null),
    fx_rate: fld(rule?.fx_rate, rule?.fx_rate != null),
    freshness_days: fld(rule?.freshness_days, rule?.freshness_days != null),
    jump_factor: fld(rule?.jump_factor, rule?.jump_factor != null),
    market_point: str(rule?.market_point),
  };
}

const STOCK_TERM_KINDS = {
  scarcity_premium: "scarcity",
  deep_stock_softening: "softening",
  velocity_drift: "velocity",
};

function stockScopeForm(seedVals, defaultVals, kind) {
  const s = isPlainObject(seedVals) ? seedVals : {};
  const d = defaultVals || {};
  if (kind === "velocity") {
    return {
      fast_window_days: fld(s.fast_window_days ?? d.fast_window_days, s.fast_window_days != null),
      fast_min_units: fld(s.fast_min_units ?? d.fast_min_units, s.fast_min_units != null),
      fast_pct: fld(s.fast_pct ?? d.fast_pct, s.fast_pct != null),
      slow_window_days: fld(s.slow_window_days ?? d.slow_window_days, s.slow_window_days != null),
      slow_pct: fld(s.slow_pct ?? d.slow_pct, s.slow_pct != null),
    };
  }
  const key = kind === "scarcity" ? "max_stock" : "min_stock";
  return {
    [key]: fld(s[key] ?? d[key], s[key] != null),
    pct: fld(s.pct ?? d.pct, s.pct != null),
  };
}

function stockTermForm(seedTerm, kind) {
  const seed = STOCK_BEHAVIOUR_SEED[
    Object.keys(STOCK_TERM_KINDS).find((k) => STOCK_TERM_KINDS[k] === kind)
  ];
  const t = isPlainObject(seedTerm) ? seedTerm : null;
  return {
    included: t != null,
    enabled: t?.enabled ?? seed.enabled,
    singles: stockScopeForm(t?.singles, seed.singles, kind),
    sealed: stockScopeForm(t?.sealed, seed.sealed, kind),
  };
}

function governanceForm(body) {
  const gov = isPlainObject(body?.governance) ? body.governance : {};
  const legacyBand = body?.approval_band_pct;
  return {
    included: isPlainObject(body?.governance) || legacyBand != null,
    move_cap_pct: fld(gov.move_cap_pct ?? GOVERNANCE_SEED.move_cap_pct, gov.move_cap_pct != null),
    approval_band_pct: fld(
      gov.approval_band_pct ?? legacyBand ?? GOVERNANCE_SEED.approval_band_pct,
      gov.approval_band_pct != null || legacyBand != null,
    ),
    approval_band_mode: gov.approval_band_mode ?? GOVERNANCE_SEED.approval_band_mode,
    freeze_windows: (Array.isArray(gov.freeze_windows) ? gov.freeze_windows : []).map(
      (w) => ({
        starts_at: str(w?.starts_at),
        ends_at: str(w?.ends_at),
        note: str(w?.note),
      }),
    ),
  };
}

function pinToForm(pin) {
  return {
    store_product_id: str(pin?.store_product_id),
    price: str(pin?.price),
    expires_at: str(pin?.expires_at).slice(0, 10),
    note: str(pin?.note),
  };
}

export function seedPricingForm(body) {
  const b = isPlainObject(body) ? body : {};
  const rules = Array.isArray(b.rules) ? b.rules : [];
  const storeRule = rules.find(isStorePlainRule) ?? null;
  return {
    meta: {
      rule: b.rule ?? null,
      format: b.format ?? null,
      market_kind: b.market_kind ?? null,
    },
    ref: {
      market_point: fld(b.market_point ?? REFERENCE_STANDING.market_point, b.market_point != null),
      fx_rate: fld(b.fx_rate ?? REFERENCE_STANDING.fx_rate, b.fx_rate != null),
      freshness_days: fld(b.freshness_days ?? REFERENCE_STANDING.freshness_days, b.freshness_days != null),
      jump_factor: fld(b.jump_factor ?? REFERENCE_STANDING.jump_factor, b.jump_factor != null),
    },
    transform: {
      present: storeRule != null,
      touched: false,
      hasTransform: isPlainObject(storeRule?.transform),
      transform: transformToForm(storeRule?.transform),
      floor: fld(storeRule?.floor, storeRule?.floor != null),
      ceiling: fld(storeRule?.ceiling, storeRule?.ceiling != null),
    },
    rules: rules.filter((r) => r !== storeRule).map(ruleToForm),
    stock: {
      scarcity_premium: stockTermForm(b.stock_behaviour?.scarcity_premium, "scarcity"),
      deep_stock_softening: stockTermForm(b.stock_behaviour?.deep_stock_softening, "softening"),
      velocity_drift: stockTermForm(b.stock_behaviour?.velocity_drift, "velocity"),
    },
    governance: governanceForm(b),
    pins: (Array.isArray(b.pins) ? b.pins : []).map(pinToForm),
  };
}

/* The candidate body, built field by field from the editor's own
 * vocabulary: only fields the owner has set (in his current body,
 * or taken up by editing) are emitted. Money and percentages travel
 * as strings, the body's own convention; whole numbers as numbers. */
export function buildPricingCandidate(form) {
  const body = {};
  if (form.meta.rule) body.rule = form.meta.rule;
  if (form.meta.format != null) body.format = form.meta.format;
  if (form.meta.market_kind != null) body.market_kind = form.meta.market_kind;
  body.market_currency = REFERENCE_STANDING.market_currency;

  const ref = form.ref;
  if (ref.market_point.isSet) body.market_point = ref.market_point.value;
  if (ref.fx_rate.isSet) body.fx_rate = ref.fx_rate.value.trim();
  if (ref.freshness_days.isSet) body.freshness_days = parseInt(ref.freshness_days.value, 10);
  if (ref.jump_factor.isSet) body.jump_factor = ref.jump_factor.value.trim();

  const rules = [];
  const st = form.transform;
  if (st.present || st.touched) {
    const rule = { scope: { level: "store" } };
    if (st.hasTransform || st.touched) {
      rule.transform = {
        bands: st.transform.bands.map((band) => ({
          max: band.max.trim() === "" ? null : band.max.trim(),
          pct: band.pct.trim() === "" ? "0" : band.pct.trim(),
          adder: band.adder.trim() === "" ? "0" : band.adder.trim(),
        })),
        rounding: st.transform.rounding,
      };
    }
    if (st.floor.isSet) rule.floor = st.floor.value.trim();
    if (st.ceiling.isSet) rule.ceiling = st.ceiling.value.trim();
    rules.push(rule);
  }
  for (const r of form.rules) rules.push(ruleToBody(r));
  if (rules.length) body.rules = rules;

  if (form.pins.length) {
    body.pins = form.pins.map((pin) => {
      const out = {
        store_product_id: pin.store_product_id.trim(),
        price: pin.price.trim(),
      };
      if (pin.expires_at) out.expires_at = `${pin.expires_at}T00:00:00Z`;
      if (pin.note.trim()) out.note = pin.note.trim();
      return out;
    });
  }

  const stock = {};
  for (const [term, kind] of Object.entries(STOCK_TERM_KINDS)) {
    const t = form.stock[term];
    if (!t.included) continue;
    const scopes = {};
    for (const scopeName of ["singles", "sealed"]) {
      const s = t[scopeName];
      if (kind === "velocity") {
        scopes[scopeName] = {
          fast_window_days: parseInt(s.fast_window_days.value, 10),
          fast_min_units: parseInt(s.fast_min_units.value, 10),
          fast_pct: s.fast_pct.value.trim(),
          slow_window_days: parseInt(s.slow_window_days.value, 10),
          slow_pct: s.slow_pct.value.trim(),
        };
      } else {
        const key = kind === "scarcity" ? "max_stock" : "min_stock";
        scopes[scopeName] = {
          [key]: parseInt(s[key].value, 10),
          pct: s.pct.value.trim(),
        };
      }
    }
    stock[term] = { enabled: t.enabled, ...scopes };
  }
  if (Object.keys(stock).length) body.stock_behaviour = stock;

  const gov = form.governance;
  if (gov.included) {
    const out = { approval_band_mode: gov.approval_band_mode };
    if (gov.move_cap_pct.isSet) out.move_cap_pct = gov.move_cap_pct.value.trim();
    if (gov.approval_band_pct.isSet) out.approval_band_pct = gov.approval_band_pct.value.trim();
    const windows = gov.freeze_windows
      .filter((w) => w.starts_at && w.ends_at)
      .map((w) => {
        const win = { starts_at: toIso(w.starts_at), ends_at: toIso(w.ends_at) };
        if (w.note.trim()) win.note = w.note.trim();
        return win;
      });
    if (windows.length) out.freeze_windows = windows;
    body.governance = out;
  }

  return body;
}

function ruleToBody(r) {
  const scope = { level: r.scope.level };
  if (r.scope.level === "game" || r.scope.level === "set") scope.game = r.scope.game.trim();
  if (r.scope.level === "set") scope.set_code = r.scope.set_code.trim();
  if (r.scope.level === "product") scope.store_product_id = r.scope.store_product_id.trim();
  if (r.scope.product_class) scope.product_class = r.scope.product_class;
  const rule = { scope };
  if (r.hasTransform) {
    rule.transform = {
      bands: r.transform.bands.map((band) => ({
        max: band.max.trim() === "" ? null : band.max.trim(),
        pct: band.pct.trim() === "" ? "0" : band.pct.trim(),
        adder: band.adder.trim() === "" ? "0" : band.adder.trim(),
      })),
      rounding: r.transform.rounding,
    };
  }
  if (r.floor.isSet) rule.floor = r.floor.value.trim();
  if (r.ceiling.isSet) rule.ceiling = r.ceiling.value.trim();
  if (r.fx_rate.isSet) rule.fx_rate = r.fx_rate.value.trim();
  if (r.freshness_days.isSet) rule.freshness_days = parseInt(r.freshness_days.value, 10);
  if (r.jump_factor.isSet) rule.jump_factor = r.jump_factor.value.trim();
  if (r.market_point) rule.market_point = r.market_point;
  return rule;
}

function toIso(localValue) {
  const d = new Date(localValue);
  return Number.isNaN(d.getTime()) ? localValue : d.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function toLocalInput(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/* ------------------------------------------------------------------ */
/* Pricing validation -- the contract's ranges, mirrored client-side. */
/* The estate still validates at write time; its refusals surface    */
/* as the intent's failure reason, as before.                        */
/* ------------------------------------------------------------------ */

function numIn(value, min, max) {
  const n = Number(value);
  return value !== "" && !Number.isNaN(n) && n >= min && n <= max;
}

function intIn(value, min, max) {
  const n = Number(value);
  return value !== "" && Number.isInteger(n) && n >= min && n <= max;
}

function validateTransform(t, where, errors) {
  if (!t.bands.length) {
    errors.push(`${where}: the transform needs at least one price band.`);
    return;
  }
  let prev = null;
  t.bands.forEach((band, i) => {
    const label = `${where}, band ${i + 1}`;
    if (band.max.trim() === "") {
      if (i !== t.bands.length - 1) {
        errors.push(`${label}: only the last band can be open-ended (no top price).`);
      }
    } else {
      const max = Number(band.max);
      if (Number.isNaN(max) || max <= 0) {
        errors.push(`${label}: the top price must be a positive amount.`);
      } else if (prev != null && max <= prev) {
        errors.push(`${label}: band top prices must ascend.`);
      } else {
        prev = max;
      }
    }
    // policy.py PCT_RANGE is inclusive: -90..1000.
    if (!numIn(band.pct, -90, 1000)) {
      errors.push(`${label}: the percentage must be between -90 and 1000.`);
    }
    const adder = Number(band.adder);
    if (band.adder.trim() === "" || Number.isNaN(adder) || adder < 0) {
      errors.push(`${label}: the flat adder must be zero or more.`);
    }
  });
  if (!["none", "nickel", "charm_99"].includes(t.rounding)) {
    errors.push(`${where}: rounding must be none, nickel or charm .99.`);
  }
}

function validateFloorCeiling(floor, ceiling, where, errors) {
  for (const [f, label] of [[floor, "floor"], [ceiling, "ceiling"]]) {
    if (f.isSet && !(Number(f.value) > 0)) {
      errors.push(`${where}: the ${label} must be a positive amount when set.`);
    }
  }
  if (floor.isSet && ceiling.isSet && Number(ceiling.value) < Number(floor.value)) {
    errors.push(`${where}: the ceiling is below the floor.`);
  }
}

export function validatePricingForm(form) {
  const errors = [];
  const ref = form.ref;
  if (ref.fx_rate.isSet && !numIn(ref.fx_rate.value, 0.01, 10)) {
    errors.push("FX rate must be between 0.01 and 10.");
  }
  if (ref.freshness_days.isSet && !intIn(ref.freshness_days.value, 1, 90)) {
    errors.push("The freshness bar must be a whole number of days, 1 to 90.");
  }
  if (ref.jump_factor.isSet && !numIn(ref.jump_factor.value, 2, 100)) {
    errors.push("The jump factor must be between 2 and 100.");
  }
  if (!["mid", "low"].includes(ref.market_point.value)) {
    errors.push("The market point must be mid or low.");
  }

  const st = form.transform;
  if (st.present || st.touched) {
    if (st.hasTransform || st.touched) validateTransform(st.transform, "Store-wide transform", errors);
    validateFloorCeiling(st.floor, st.ceiling, "Store-wide rule", errors);
  }

  const signatures = new Map();
  const noteScope = (scope, where) => {
    const sig = scopeSignature(scope);
    if (signatures.has(sig)) {
      errors.push(
        `${where}: another rule already covers exactly this scope (${signatures.get(sig)}). ` +
          "Two rules at the same scope are refused -- merge them into one.",
      );
    } else {
      signatures.set(sig, where);
    }
  };
  if (st.present || st.touched) noteScope({ level: "store" }, "Store-wide rule");
  form.rules.forEach((r, i) => {
    const where = `Scoped rule ${i + 1}`;
    if ((r.scope.level === "game" || r.scope.level === "set") && !r.scope.game.trim()) {
      errors.push(`${where}: a ${r.scope.level} rule needs its game.`);
    }
    if (r.scope.level === "set" && !r.scope.set_code.trim()) {
      errors.push(`${where}: a set rule needs its set code.`);
    }
    if (r.scope.level === "product" && !r.scope.store_product_id.trim()) {
      errors.push(`${where}: a product rule needs the product's store ID.`);
    }
    noteScope(
      {
        level: r.scope.level,
        game: r.scope.game.trim(),
        set_code: r.scope.set_code.trim(),
        store_product_id: r.scope.store_product_id.trim(),
        product_class: r.scope.product_class || undefined,
      },
      where,
    );
    if (r.hasTransform) validateTransform(r.transform, where, errors);
    validateFloorCeiling(r.floor, r.ceiling, where, errors);
    if (r.fx_rate.isSet && !numIn(r.fx_rate.value, 0.01, 10)) {
      errors.push(`${where}: the FX rate override must be between 0.01 and 10.`);
    }
    if (r.freshness_days.isSet && !intIn(r.freshness_days.value, 1, 90)) {
      errors.push(`${where}: the freshness override must be a whole number of days, 1 to 90.`);
    }
    if (r.jump_factor.isSet && !numIn(r.jump_factor.value, 2, 100)) {
      errors.push(`${where}: the jump factor override must be between 2 and 100.`);
    }
    if (r.market_point && !["mid", "low"].includes(r.market_point)) {
      errors.push(`${where}: the market point override must be mid or low.`);
    }
  });

  for (const [term, kind] of Object.entries(STOCK_TERM_KINDS)) {
    const t = form.stock[term];
    if (!t.included) continue;
    const label = term.replaceAll("_", " ");
    for (const scopeName of ["singles", "sealed"]) {
      const s = t[scopeName];
      const where = `${label} (${scopeName})`;
      if (kind === "velocity") {
        if (!intIn(s.fast_window_days.value, 1, 365)) errors.push(`${where}: the fast window must be 1 to 365 days.`);
        if (!intIn(s.slow_window_days.value, 1, 365)) errors.push(`${where}: the slow window must be 1 to 365 days.`);
        if (!intIn(s.fast_min_units.value, 1, Number.MAX_SAFE_INTEGER)) errors.push(`${where}: fast sales need at least 1 unit.`);
        if (!numIn(s.fast_pct.value, -50, 100)) errors.push(`${where}: the fast drift must be between -50% and 100%.`);
        if (!numIn(s.slow_pct.value, -50, 100)) errors.push(`${where}: the slow drift must be between -50% and 100%.`);
      } else {
        const key = kind === "scarcity" ? "max_stock" : "min_stock";
        const min = kind === "scarcity" ? 0 : 1;
        if (!intIn(s[key].value, min, Number.MAX_SAFE_INTEGER)) {
          errors.push(`${where}: the stock level must be a whole number of ${min} or more.`);
        }
        if (!numIn(s.pct.value, -50, 100)) {
          errors.push(`${where}: the percentage must be between -50% and 100%.`);
        }
      }
    }
  }

  const gov = form.governance;
  if (gov.included) {
    if (gov.move_cap_pct.isSet && !numIn(gov.move_cap_pct.value, 0.1, 1000)) {
      errors.push("The move cap must be between 0.1% and 1000%.");
    }
    if (gov.approval_band_pct.isSet && !numIn(gov.approval_band_pct.value, 0.01, 1000)) {
      errors.push("The approval band must be a positive percentage, up to 1000%.");
    }
    if (!["flag", "hold"].includes(gov.approval_band_mode)) {
      errors.push("The approval band mode must be flag or hold.");
    }
    gov.freeze_windows.forEach((w, i) => {
      if (!w.starts_at || !w.ends_at) {
        errors.push(`Freeze window ${i + 1}: both a start and an end are needed.`);
      } else if (new Date(w.ends_at) <= new Date(w.starts_at)) {
        errors.push(`Freeze window ${i + 1}: the end must be after the start.`);
      }
    });
  }

  const pinProducts = new Set();
  form.pins.forEach((pin, i) => {
    const where = `Pin ${i + 1}`;
    if (!pin.store_product_id.trim()) errors.push(`${where}: the product's store ID is needed.`);
    if (!(Number(pin.price) > 0)) errors.push(`${where}: the pinned price must be a positive amount.`);
    const id = pin.store_product_id.trim();
    if (id && pinProducts.has(id)) {
      errors.push(`${where}: there is already a pin for this product -- one pin per product.`);
    }
    pinProducts.add(id);
  });

  return errors;
}

/* ------------------------------------------------------------------ */
/* Buylist form model                                                  */
/* ------------------------------------------------------------------ */

function buylistBandForm(band) {
  const conditions = {};
  for (const [key] of BUYLIST_CONDITIONS) {
    const c = isPlainObject(band?.conditions) ? band.conditions[key] : null;
    conditions[key] = isPlainObject(c)
      ? {
          offered: true,
          cash_pct: str(c.cash_pct),
          credit_pct: str(c.credit_pct),
          source: c.source ?? PROVENANCE_RECOMMENDED,
        }
      : { offered: false, cash_pct: "", credit_pct: "", source: PROVENANCE_RECOMMENDED };
  }
  return {
    name: str(band?.name),
    min_exclusive: str(band?.min_exclusive),
    max_inclusive: str(band?.max_inclusive),
    stock_gate: str(band?.stock_gate ?? ""),
    stock_gate_source: band?.stock_gate_source ?? PROVENANCE_RECOMMENDED,
    overstocked: !!band?.overstocked,
    overstocked_source: band?.overstocked_source ?? PROVENANCE_RECOMMENDED,
    conditions,
  };
}

export function seedBuylistForm(body) {
  const b = isPlainObject(body) ? body : BUYLIST_SEED_BODY;
  const bands =
    Array.isArray(b.bands) && b.bands.length ? b.bands : BUYLIST_SEED_BODY.bands;
  return { enabled: b.enabled ?? true, bands: bands.map(buylistBandForm) };
}

export function emptyBuylistBand() {
  return buylistBandForm({
    name: "",
    min_exclusive: null,
    max_inclusive: null,
    stock_gate: null,
    conditions: {},
  });
}

export function buildBuylistCandidate(form) {
  return {
    rule: "buylist_ladder_v1",
    enabled: form.enabled,
    bands: form.bands.map((band) => {
      const conditions = {};
      for (const [key] of BUYLIST_CONDITIONS) {
        const c = band.conditions[key];
        if (!c.offered) continue;
        conditions[key] = {
          cash_pct: c.cash_pct.trim(),
          credit_pct: c.credit_pct.trim(),
          source: c.source,
        };
      }
      return {
        name: band.name.trim(),
        min_exclusive: band.min_exclusive.trim() === "" ? null : band.min_exclusive.trim(),
        max_inclusive: band.max_inclusive.trim() === "" ? null : band.max_inclusive.trim(),
        conditions,
        stock_gate: parseInt(band.stock_gate, 10),
        stock_gate_source: band.stock_gate_source,
        overstocked: band.overstocked,
        overstocked_source: band.overstocked_source,
      };
    }),
  };
}

export function validateBuylistForm(form) {
  const errors = [];
  if (!form.bands.length) {
    errors.push("The ladder needs at least one price band.");
    return errors;
  }
  form.bands.forEach((band, i) => {
    const where = `Band ${i + 1}${band.name ? ` (${band.name})` : ""}`;
    if (!band.name.trim()) errors.push(`${where}: a band needs a name.`);
    const min = band.min_exclusive.trim();
    const max = band.max_inclusive.trim();
    if (min !== "" && !(Number(min) >= 0)) errors.push(`${where}: the band floor must be zero or more.`);
    if (max !== "" && !(Number(max) >= 0)) errors.push(`${where}: the band ceiling must be zero or more.`);
    if (min !== "" && max !== "" && Number(max) <= Number(min)) {
      errors.push(`${where}: the band ceiling must be above its floor.`);
    }
    if (!intIn(band.stock_gate, 0, Number.MAX_SAFE_INTEGER)) {
      errors.push(`${where}: the stock gate must be a whole number of 0 or more.`);
    }
    for (const [key, label] of BUYLIST_CONDITIONS) {
      const c = band.conditions[key];
      if (!c.offered) continue;
      if (!numIn(c.cash_pct, 0, 100)) errors.push(`${where}, ${label}: the cash percentage must be between 0 and 100.`);
      if (!numIn(c.credit_pct, 0, 100)) errors.push(`${where}, ${label}: the credit percentage must be between 0 and 100.`);
    }
  });
  return errors;
}

/* ------------------------------------------------------------------ */
/* Editor components                                                   */
/* ------------------------------------------------------------------ */

function setPath(obj, path, value) {
  if (!path.length) return value;
  const [head, ...rest] = path;
  const base = Array.isArray(obj) ? [...obj] : { ...(obj ?? {}) };
  base[head] = setPath(base[head], rest, value);
  return base;
}

function Field({ label, recommended, children, hint }) {
  return (
    <label className="hq-field">
      <span className="hq-field__label">
        {label}
        {recommended && <RecMark />}
      </span>
      {children}
      {hint && <span className="hq-field__hint">{hint}</span>}
    </label>
  );
}

function NumField({ label, field, onChange, step, min, suffix, hint, placeholder, markUnset = true }) {
  return (
    <Field label={label} recommended={markUnset && !field.isSet} hint={hint}>
      <span className="hq-field__row">
        <input
          type="number"
          step={step}
          min={min}
          value={field.value}
          placeholder={placeholder}
          onChange={(e) => onChange({ value: e.target.value, isSet: true })}
        />
        {suffix && <span className="hq-field__suffix">{suffix}</span>}
      </span>
    </Field>
  );
}

/* An optional money field (floor / ceiling): set, or cleared back
 * to unset -- an unset floor is no floor, not a recommended one, so
 * it carries a clear control instead of a recommendation marker. */
function OptionalMoneyField({ label, field, onChange }) {
  return (
    <Field label={label}>
      <span className="hq-field__row">
        <input
          type="number"
          step="0.01"
          min="0"
          value={field.isSet ? field.value : ""}
          placeholder="Not set"
          onChange={(e) => onChange({ value: e.target.value, isSet: true })}
        />
        {field.isSet && (
          <button
            type="button"
            className="hq-btn hq-btn--small"
            onClick={() => onChange({ value: "", isSet: false })}
          >
            Clear
          </button>
        )}
      </span>
    </Field>
  );
}

const ROUNDING_OPTIONS = [
  ["none", "No rounding — exact cents"],
  ["nickel", "Nearest nickel (5¢)"],
  ["charm_99", "Charm pricing (.99)"],
];

export function TransformFields({ transform, onChange }) {
  const setBand = (i, key, value) =>
    onChange({
      ...transform,
      bands: transform.bands.map((b, j) => (j === i ? { ...b, [key]: value } : b)),
    });
  return (
    <div className="hq-transform">
      <div className="hq-bands">
        {transform.bands.map((band, i) => (
          <div className="hq-bandrow" key={i}>
            <span className="hq-bandrow__label">
              {i === 0 ? "Market up to" : "Then up to"}
            </span>
            <input
              type="number"
              step="0.01"
              min="0"
              value={band.max}
              placeholder={i === transform.bands.length - 1 ? "Any price" : ""}
              aria-label={`Band ${i + 1} top price`}
              onChange={(e) => setBand(i, "max", e.target.value)}
            />
            <span className="hq-bandrow__label">markup</span>
            <input
              type="number"
              step="0.5"
              value={band.pct}
              aria-label={`Band ${i + 1} percentage`}
              onChange={(e) => setBand(i, "pct", e.target.value)}
            />
            <span className="hq-bandrow__label">% +</span>
            <input
              type="number"
              step="0.01"
              min="0"
              value={band.adder}
              aria-label={`Band ${i + 1} flat adder`}
              onChange={(e) => setBand(i, "adder", e.target.value)}
            />
            <span className="hq-bandrow__label">flat</span>
            {transform.bands.length > 1 && (
              <button
                type="button"
                className="hq-btn hq-btn--small"
                onClick={() =>
                  onChange({
                    ...transform,
                    bands: transform.bands.filter((_, j) => j !== i),
                  })
                }
              >
                Remove
              </button>
            )}
          </div>
        ))}
      </div>
      <div className="hq-fieldrow">
        <button
          type="button"
          className="hq-btn hq-btn--small"
          onClick={() =>
            onChange({
              ...transform,
              bands: [...transform.bands, { max: "", pct: "0", adder: "0" }],
            })
          }
        >
          Add a price band
        </button>
        <Field label="Rounding">
          <select
            value={transform.rounding}
            onChange={(e) => onChange({ ...transform, rounding: e.target.value })}
          >
            {ROUNDING_OPTIONS.map(([v, label]) => (
              <option key={v} value={v}>
                {label}
              </option>
            ))}
          </select>
        </Field>
      </div>
    </div>
  );
}

function RuleEditor({ rule, index, onChange, onRemove }) {
  const set = (path, value) => onChange(setPath(rule, path, value));
  const setField = (name, f) => set([name], f);
  const level = rule.scope.level;
  return (
    <div className="hq-rule">
      <div className="hq-rule__head">
        <strong>Rule {index + 1}</strong>
        <button type="button" className="hq-btn hq-btn--small" onClick={onRemove}>
          Remove rule
        </button>
      </div>
      <div className="hq-fieldrow">
        <Field label="Covers">
          <select
            value={level}
            onChange={(e) => set(["scope", "level"], e.target.value)}
          >
            <option value="store">Whole store</option>
            <option value="game">One game</option>
            <option value="set">One set</option>
            <option value="product">One product</option>
          </select>
        </Field>
        {(level === "game" || level === "set") && (
          <Field label="Game">
            <input
              type="text"
              value={rule.scope.game}
              placeholder="pokemon"
              onChange={(e) => set(["scope", "game"], e.target.value)}
            />
          </Field>
        )}
        {level === "set" && (
          <Field label="Set code">
            <input
              type="text"
              value={rule.scope.set_code}
              placeholder="swsh12"
              onChange={(e) => set(["scope", "set_code"], e.target.value)}
            />
          </Field>
        )}
        {level === "product" && (
          <Field label="Store product ID">
            <input
              type="text"
              value={rule.scope.store_product_id}
              placeholder="sprod_…"
              onChange={(e) => set(["scope", "store_product_id"], e.target.value)}
            />
          </Field>
        )}
        {level !== "product" && (
          <Field label="Product class">
            <select
              value={rule.scope.product_class}
              onChange={(e) => set(["scope", "product_class"], e.target.value)}
            >
              <option value="">Singles and sealed</option>
              <option value="single">Singles only</option>
              <option value="sealed">Sealed only</option>
            </select>
          </Field>
        )}
      </div>
      <label className="hq-check">
        <input
          type="checkbox"
          checked={rule.hasTransform}
          onChange={(e) => set(["hasTransform"], e.target.checked)}
        />{" "}
        Give this scope its own markup
      </label>
      {rule.hasTransform && (
        <TransformFields
          transform={rule.transform}
          onChange={(t) => set(["transform"], t)}
        />
      )}
      <div className="hq-fieldrow">
        <OptionalMoneyField label="Floor" field={rule.floor} onChange={(f) => setField("floor", f)} />
        <OptionalMoneyField label="Ceiling" field={rule.ceiling} onChange={(f) => setField("ceiling", f)} />
        <NumField label="FX rate override" field={rule.fx_rate} step="0.01" markUnset={false} hint="Blank inherits." onChange={(f) => setField("fx_rate", f)} />
        <NumField label="Freshness override (days)" field={rule.freshness_days} step="1" markUnset={false} hint="Blank inherits." onChange={(f) => setField("freshness_days", f)} />
        <NumField label="Jump factor override" field={rule.jump_factor} step="0.5" markUnset={false} hint="Blank inherits." onChange={(f) => setField("jump_factor", f)} />
        <Field label="Market point override">
          <select
            value={rule.market_point}
            onChange={(e) => set(["market_point"], e.target.value)}
          >
            <option value="">Inherit</option>
            <option value="mid">Mid</option>
            <option value="low">Low</option>
          </select>
        </Field>
      </div>
    </div>
  );
}

function emptyRule() {
  return ruleToForm({ scope: { level: "game" } });
}

const STOCK_TERM_TEXT = {
  scarcity_premium: {
    title: "Scarcity premium",
    blurb: "When a product's stock runs to its last copies, its price firms up.",
  },
  deep_stock_softening: {
    title: "Deep-stock softening",
    blurb: "When a product piles up, its price eases to move it.",
  },
  velocity_drift: {
    title: "Velocity drift",
    blurb: "Prices respond to how fast a product sells — steady sellers hold, quiet ones drift.",
  },
};

function StockTermEditor({ term, kind, value, onChange }) {
  const text = STOCK_TERM_TEXT[term];
  const set = (path, v) => onChange(setPath(value, path, v));
  const setScoped = (scopeName, name, f) =>
    onChange(
      setPath(
        setPath(value, [scopeName, name], f),
        ["included"],
        true,
      ),
    );
  const scopeFields = (scopeName) => {
    const s = value[scopeName];
    if (kind === "velocity") {
      return (
        <>
          <NumField label="Sells fast: window (days)" field={s.fast_window_days} step="1" onChange={(f) => setScoped(scopeName, "fast_window_days", f)} />
          <NumField label="Sells fast: units in window" field={s.fast_min_units} step="1" onChange={(f) => setScoped(scopeName, "fast_min_units", f)} />
          <NumField label="Fast drift" field={s.fast_pct} step="0.5" suffix="%" onChange={(f) => setScoped(scopeName, "fast_pct", f)} />
          <NumField label="Quiet after (days)" field={s.slow_window_days} step="1" onChange={(f) => setScoped(scopeName, "slow_window_days", f)} />
          <NumField label="Slow drift" field={s.slow_pct} step="0.5" suffix="%" onChange={(f) => setScoped(scopeName, "slow_pct", f)} />
        </>
      );
    }
    const key = kind === "scarcity" ? "max_stock" : "min_stock";
    const keyLabel = kind === "scarcity" ? "At or below this stock" : "At or above this stock";
    return (
      <>
        <NumField label={keyLabel} field={s[key]} step="1" onChange={(f) => setScoped(scopeName, key, f)} />
        <NumField label="Price change" field={s.pct} step="0.5" suffix="%" onChange={(f) => setScoped(scopeName, "pct", f)} />
      </>
    );
  };
  return (
    <div className={`hq-term${value.included ? "" : " hq-term--off"}`}>
      <div className="hq-term__head">
        <strong>{text.title}</strong>
        <label className="hq-check">
          <input
            type="checkbox"
            checked={value.included}
            onChange={(e) => set(["included"], e.target.checked)}
          />{" "}
          In my policy
        </label>
        <label className="hq-check">
          <input
            type="checkbox"
            checked={value.enabled}
            disabled={!value.included}
            onChange={(e) => set(["enabled"], e.target.checked)}
          />{" "}
          Switched on
        </label>
      </div>
      <p className="hq-card__sub">{text.blurb}</p>
      {!value.included && (
        <p className="hq-card__line">
          Not in your policy — the values shown are Verity's recommendations.
          Include the term to adopt them, as shown or edited.
        </p>
      )}
      <div className="hq-fieldrow">
        <div className="hq-scopegroup">
          <h4>Singles</h4>
          {scopeFields("singles")}
        </div>
        <div className="hq-scopegroup">
          <h4>Sealed</h4>
          {scopeFields("sealed")}
        </div>
      </div>
    </div>
  );
}

export function PricingEditor({ form, setForm }) {
  const set = (path, value) => setForm((f) => setPath(f, path, value));
  const setRef = (name, f) => set(["ref", name], f);
  const ref = form.ref;
  const st = form.transform;
  const gov = form.governance;
  const todayPlus30 = (() => {
    const d = new Date(Date.now() + 30 * 24 * 3600 * 1000);
    return d.toISOString().slice(0, 10);
  })();
  const today = new Date().toISOString().slice(0, 10);
  const soon = new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString().slice(0, 10);

  return (
    <div className="hq-editor-sections">
      <div className="hq-section">
        <h3>Reference — what “market” means</h3>
        <div className="hq-fieldrow">
          <Field label="Market currency" hint="Set by Verity — market facts are read in US dollars.">
            <input type="text" value="USD" disabled readOnly />
          </Field>
          <Field label="Market point" recommended={!ref.market_point.isSet}>
            <select
              value={ref.market_point.value}
              onChange={(e) => setRef("market_point", { value: e.target.value, isSet: true })}
            >
              <option value="mid">Mid — the reported market price</option>
              <option value="low">Low — the recorded low, where kept</option>
            </select>
          </Field>
          <NumField label="FX rate (USD → your currency)" field={ref.fx_rate} step="0.01" onChange={(f) => setRef("fx_rate", f)} />
          <NumField label="Freshness bar (days)" field={ref.freshness_days} step="1" hint="Older market facts hold the product instead of pricing it." onChange={(f) => setRef("freshness_days", f)} />
          <NumField label="Jump factor" field={ref.jump_factor} step="0.5" hint="A market move this large against the last reading holds for review." onChange={(f) => setRef("jump_factor", f)} />
        </div>
      </div>

      <div className="hq-section">
        <h3>Markup — store-wide</h3>
        <p className="hq-card__sub">
          Applied to the market price, band by band, unless a scoped rule
          below overrides it for its products.
        </p>
        <TransformFields
          transform={st.transform}
          onChange={(t) =>
            setForm((f) =>
              setPath(setPath(f, ["transform", "transform"], t), ["transform", "touched"], true),
            )
          }
        />
        <div className="hq-fieldrow">
          <OptionalMoneyField
            label="Floor — no price lands below"
            field={st.floor}
            onChange={(f2) =>
              setForm((f) =>
                setPath(setPath(f, ["transform", "floor"], f2), ["transform", "touched"], true),
              )
            }
          />
          <OptionalMoneyField
            label="Ceiling — no price lands above"
            field={st.ceiling}
            onChange={(f2) =>
              setForm((f) =>
                setPath(setPath(f, ["transform", "ceiling"], f2), ["transform", "touched"], true),
              )
            }
          />
        </div>
      </div>

      <div className="hq-section">
        <h3>Scoped rules</h3>
        <p className="hq-card__sub">
          A rule at a narrower scope wins over the store-wide rule, field
          by field; fields it doesn't mention are inherited. Two rules
          covering exactly the same scope are refused — merge them.
        </p>
        {form.rules.map((rule, i) => (
          <RuleEditor
            key={i}
            rule={rule}
            index={i}
            onChange={(r) => set(["rules", i], r)}
            onRemove={() =>
              setForm((f) => ({ ...f, rules: f.rules.filter((_, j) => j !== i) }))
            }
          />
        ))}
        <button
          type="button"
          className="hq-btn hq-btn--small"
          onClick={() => setForm((f) => ({ ...f, rules: [...f.rules, emptyRule()] }))}
        >
          Add a scoped rule
        </button>
      </div>

      <div className="hq-section">
        <h3>Stock &amp; velocity</h3>
        {Object.entries(STOCK_TERM_KINDS).map(([term, kind]) => (
          <StockTermEditor
            key={term}
            term={term}
            kind={kind}
            value={form.stock[term]}
            onChange={(v) => set(["stock", term], v)}
          />
        ))}
      </div>

      <div className="hq-section">
        <h3>Change governance</h3>
        <label className="hq-check">
          <input
            type="checkbox"
            checked={gov.included}
            onChange={(e) => set(["governance", "included"], e.target.checked)}
          />{" "}
          Govern how big a single run's price moves can be
        </label>
        {!gov.included && (
          <p className="hq-card__line">
            Not in your policy — the values shown are Verity's
            recommendations. Include governance to adopt them, as shown
            or edited.
          </p>
        )}
        <div className="hq-fieldrow">
          <NumField
            label="Move cap"
            field={gov.move_cap_pct}
            step="1"
            suffix="%"
            hint="No single run moves a price by more than this; bigger moves are clamped and flagged."
            onChange={(f) =>
              setForm((prev) =>
                setPath(setPath(prev, ["governance", "move_cap_pct"], f), ["governance", "included"], true),
              )
            }
          />
          <NumField
            label="Approval band"
            field={gov.approval_band_pct}
            step="1"
            suffix="%"
            hint="Moves at or beyond this size are the ones that stand out on your receipts — or wait for you, in hold mode."
            onChange={(f) =>
              setForm((prev) =>
                setPath(setPath(prev, ["governance", "approval_band_pct"], f), ["governance", "included"], true),
              )
            }
          />
          <Field label="Band mode">
            <select
              value={gov.approval_band_mode}
              onChange={(e) =>
                setForm((prev) =>
                  setPath(
                    setPath(prev, ["governance", "approval_band_mode"], e.target.value),
                    ["governance", "included"],
                    true,
                  ),
                )
              }
            >
              <option value="flag">Flag — apply, and mark the receipt</option>
              <option value="hold">Hold — wait for my approval</option>
            </select>
          </Field>
        </div>
        <h4>Freeze windows — prices don't move at all</h4>
        {gov.freeze_windows.map((w, i) => (
          <div className="hq-freeze" key={i}>
            <Field label="Starts">
              <input
                type="datetime-local"
                value={toLocalInput(w.starts_at) || w.starts_at}
                onChange={(e) => set(["governance", "freeze_windows", i, "starts_at"], e.target.value)}
              />
            </Field>
            <Field label="Ends">
              <input
                type="datetime-local"
                value={toLocalInput(w.ends_at) || w.ends_at}
                onChange={(e) => set(["governance", "freeze_windows", i, "ends_at"], e.target.value)}
              />
            </Field>
            <Field label="Note">
              <input
                type="text"
                value={w.note}
                placeholder="Boxing Day event"
                onChange={(e) => set(["governance", "freeze_windows", i, "note"], e.target.value)}
              />
            </Field>
            <button
              type="button"
              className="hq-btn hq-btn--small"
              onClick={() =>
                setForm((f) =>
                  setPath(f, ["governance", "freeze_windows"], f.governance.freeze_windows.filter((_, j) => j !== i)),
                )
              }
            >
              Remove
            </button>
          </div>
        ))}
        <button
          type="button"
          className="hq-btn hq-btn--small"
          onClick={() =>
            setForm((f) =>
              setPath(
                setPath(f, ["governance", "freeze_windows"], [
                  ...f.governance.freeze_windows,
                  { starts_at: "", ends_at: "", note: "" },
                ]),
                ["governance", "included"],
                true,
              ),
            )
          }
        >
          Add a freeze window
        </button>
      </div>

      <div className="hq-section">
        <h3>Pins — your own price for one product</h3>
        <p className="hq-card__sub">
          A pin prices the product at your number even when the market
          facts are missing or stale — never against the price gate.
          Pins lapse on their expiry date and the product returns to
          its standing rules; a pin never restores an old price.
        </p>
        {form.pins.map((pin, i) => {
          const lapsed = pin.expires_at && pin.expires_at < today;
          const lapsingSoon = pin.expires_at && !lapsed && pin.expires_at <= soon;
          return (
            <div className="hq-pin" key={i}>
              <div className="hq-fieldrow">
                <Field label="Store product ID">
                  <input
                    type="text"
                    value={pin.store_product_id}
                    placeholder="sprod_…"
                    onChange={(e) => set(["pins", i, "store_product_id"], e.target.value)}
                  />
                </Field>
                <Field label="Your price">
                  <input
                    type="number"
                    step="0.01"
                    min="0"
                    value={pin.price}
                    onChange={(e) => set(["pins", i, "price"], e.target.value)}
                  />
                </Field>
                <Field label="Expires">
                  <input
                    type="date"
                    value={pin.expires_at}
                    onChange={(e) => set(["pins", i, "expires_at"], e.target.value)}
                  />
                </Field>
                <Field label="Note">
                  <input
                    type="text"
                    value={pin.note}
                    onChange={(e) => set(["pins", i, "note"], e.target.value)}
                  />
                </Field>
                <button
                  type="button"
                  className="hq-btn hq-btn--small"
                  onClick={() =>
                    setForm((f) => ({ ...f, pins: f.pins.filter((_, j) => j !== i) }))
                  }
                >
                  Remove
                </button>
              </div>
              {lapsed && (
                <p className="hq-pin__warn">
                  This pin has lapsed — the product is priced by its
                  standing rules again. Re-applying the policy with a
                  future date makes it a new pin.
                </p>
              )}
              {lapsingSoon && (
                <p className="hq-pin__warn">This pin lapses within a week.</p>
              )}
            </div>
          );
        })}
        <button
          type="button"
          className="hq-btn hq-btn--small"
          onClick={() =>
            setForm((f) => ({
              ...f,
              pins: [
                ...f.pins,
                { store_product_id: "", price: "", expires_at: todayPlus30, note: "" },
              ],
            }))
          }
        >
          Add a pin
        </button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Buylist editor                                                      */
/* ------------------------------------------------------------------ */

function SourceMark({ source }) {
  if (source === PROVENANCE_CONFIRMED) return <ConfirmedMark />;
  if (source === PROVENANCE_RECOMMENDED) return <RecMark />;
  return null;
}

function BuylistBandEditor({ band, index, onChange, onRemove }) {
  const set = (path, value) => onChange(setPath(band, path, value));
  const setCell = (cond, key, value) =>
    // A cell the owner types into is his own stated value from that
    // moment: its provenance becomes "confirmed" (by him, in his
    // editor), replacing the seed's recommendation mark.
    onChange(
      setPath(
        setPath(band, ["conditions", cond, key], value),
        ["conditions", cond, "source"],
        PROVENANCE_CONFIRMED,
      ),
    );
  return (
    <div className="hq-rule">
      <div className="hq-rule__head">
        <span className="hq-bandname">
          <input
            type="text"
            value={band.name}
            placeholder="Band name, e.g. > $100"
            aria-label={`Band ${index + 1} name`}
            onChange={(e) => set(["name"], e.target.value)}
          />
        </span>
        <button type="button" className="hq-btn hq-btn--small" onClick={onRemove}>
          Remove band
        </button>
      </div>
      <div className="hq-fieldrow">
        <Field label="Cards worth more than">
          <span className="hq-field__row">
            <input
              type="number"
              step="0.01"
              min="0"
              value={band.min_exclusive}
              placeholder="No floor"
              onChange={(e) => set(["min_exclusive"], e.target.value)}
            />
          </span>
        </Field>
        <Field label="And no more than">
          <span className="hq-field__row">
            <input
              type="number"
              step="0.01"
              min="0"
              value={band.max_inclusive}
              placeholder="No ceiling"
              onChange={(e) => set(["max_inclusive"], e.target.value)}
            />
          </span>
        </Field>
        <Field
          label={
            <>
              Stock gate — buying closes at this many in stock <SourceMark source={band.stock_gate_source} />
            </>
          }
        >
          <span className="hq-field__row">
            <input
              type="number"
              step="1"
              min="0"
              value={band.stock_gate}
              onChange={(e) =>
                onChange(
                  setPath(
                    setPath(band, ["stock_gate"], e.target.value),
                    ["stock_gate_source"],
                    PROVENANCE_CONFIRMED,
                  ),
                )
              }
            />
          </span>
        </Field>
        <label className="hq-check">
          <input
            type="checkbox"
            checked={band.overstocked}
            onChange={(e) =>
              onChange(
                setPath(
                  setPath(band, ["overstocked"], e.target.checked),
                  ["overstocked_source"],
                  PROVENANCE_CONFIRMED,
                ),
              )
            }
          />{" "}
          Keep buying when overstocked <SourceMark source={band.overstocked_source} />
        </label>
      </div>
      <div className="hq-ladder">
        <div className="hq-ladder__row hq-ladder__row--head">
          <span>Condition</span>
          <span>Buy?</span>
          <span>Cash %</span>
          <span>Credit %</span>
          <span></span>
        </div>
        {BUYLIST_CONDITIONS.map(([key, label]) => {
          const c = band.conditions[key];
          return (
            <div className="hq-ladder__row" key={key}>
              <span>{label}</span>
              <span>
                <input
                  type="checkbox"
                  checked={c.offered}
                  aria-label={`Buy ${label} in this band`}
                  onChange={(e) => set(["conditions", key, "offered"], e.target.checked)}
                />
              </span>
              <span>
                <input
                  type="number"
                  step="1"
                  min="0"
                  max="100"
                  value={c.cash_pct}
                  disabled={!c.offered}
                  aria-label={`${label} cash percentage`}
                  onChange={(e) => setCell(key, "cash_pct", e.target.value)}
                />
              </span>
              <span>
                <input
                  type="number"
                  step="1"
                  min="0"
                  max="100"
                  value={c.credit_pct}
                  disabled={!c.offered}
                  aria-label={`${label} credit percentage`}
                  onChange={(e) => setCell(key, "credit_pct", e.target.value)}
                />
              </span>
              <span>{c.offered && <SourceMark source={c.source} />}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function BuylistEditor({ form, setForm }) {
  const set = (path, value) => setForm((f) => setPath(f, path, value));
  return (
    <div className="hq-editor-sections">
      <p className="hq-card__line">
        Your buylist ladder: what you pay for a card, by its value band
        and its condition — cash, or more in store credit. One cell is{" "}
        <ConfirmedMark /> from your BinderPOS settings (the &gt; $100
        band's Near Mint cell, its stock gate and its overstocked
        toggle). Everything marked <RecMark /> is Verity's best guess
        until you change it — changing a value makes it yours.
      </p>
      <label className="hq-check">
        <input
          type="checkbox"
          checked={form.enabled}
          onChange={(e) => set(["enabled"], e.target.checked)}
        />{" "}
        Buylist switched on
      </label>
      {form.bands.map((band, i) => (
        <BuylistBandEditor
          key={i}
          band={band}
          index={i}
          onChange={(b) => set(["bands", i], b)}
          onRemove={() =>
            setForm((f) => ({ ...f, bands: f.bands.filter((_, j) => j !== i) }))
          }
        />
      ))}
      <button
        type="button"
        className="hq-btn hq-btn--small"
        onClick={() =>
          setForm((f) => ({ ...f, bands: [...f.bands, emptyBuylistBand()] }))
        }
      >
        Add a price band
      </button>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Policy home: current version + history per family (scope 3.6/5.2) */
/* ------------------------------------------------------------------ */

export function PolicyHome({
  family,
  familyState,
  stateAsOf,
  fallbackCurrent,
  fallbackVersions,
  onReapply,
  submitting,
}) {
  const [pendingVersion, setPendingVersion] = useState(null);
  const [note, setNote] = useState("");
  const label = family === "buylist" ? "Buylist" : "Pricing";

  const confirmBlock = pendingVersion != null && (
    <div className="hq-editor__confirm">
      Version {pendingVersion} becomes the live {label.toLowerCase()}{" "}
      policy again, as a new version.{" "}
      <input
        type="text"
        value={note}
        placeholder="Note (optional)"
        onChange={(e) => setNote(e.target.value)}
      />{" "}
      <button
        type="button"
        className="hq-btn hq-btn--apply"
        disabled={submitting}
        onClick={() => {
          onReapply(pendingVersion, note);
          setPendingVersion(null);
          setNote("");
        }}
      >
        Confirm re-apply
      </button>{" "}
      <button
        type="button"
        className="hq-btn"
        disabled={submitting}
        onClick={() => setPendingVersion(null)}
      >
        Cancel
      </button>
    </div>
  );

  if (familyState) {
    const current = isPlainObject(familyState.current) ? familyState.current : null;
    const versions = Array.isArray(familyState.versions) ? familyState.versions : [];
    return (
      <div className="hq-policy-home">
        {familyState.written && current ? (
          <>
            <p className="hq-card__line">
              Your store is on <strong>{label.toLowerCase()} version {current.version}</strong>
              {current.effective_at && (
                <>, in effect since {dateTimeLabel(current.effective_at)}</>
              )}
              {current.author && <>, set by {current.author}</>}.
            </p>
            {current.change_note && (
              <p className="hq-card__line">“{current.change_note}”</p>
            )}
          </>
        ) : (
          <p className="hq-card__line">
            No {label.toLowerCase()} policy has been written for your
            store yet — the editor below starts from Verity's
            recommended defaults. Previewing them changes nothing until
            you apply.
          </p>
        )}
        {versions.length > 0 && (
          <>
            <h3>Version history</h3>
            <ul className="hq-trend">
              {versions.map((v) => (
                <li key={v.version}>
                  <span>
                    Version {v.version}
                    {v.current ? " — current" : ""}
                    {v.author ? ` · by ${v.author}` : ""}
                    {v.effective_at ? ` · ${dateTimeLabel(v.effective_at)}` : ""}
                    {v.change_note ? ` · “${v.change_note}”` : ""}
                    {v.superseded_at ? ` · superseded ${dateTimeLabel(v.superseded_at)}` : ""}
                  </span>
                  {!v.current && (
                    <button
                      type="button"
                      className="hq-btn hq-btn--small"
                      disabled={submitting}
                      onClick={() => setPendingVersion(v.version)}
                    >
                      Re-apply
                    </button>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
        {confirmBlock}
        {stateAsOf && (
          <p className="hq-card__asof">
            Policy state as posted {stateAsOf} — it refreshes after each
            pricing run and daily.
          </p>
        )}
      </div>
    );
  }

  /* No posted state yet: fall back to HQ's own intent history, the
   * contract's standing fallback (section 10). */
  return (
    <div className="hq-policy-home">
      {fallbackCurrent != null ? (
        <p className="hq-card__line">
          Your store is on <strong>{label.toLowerCase()} version {fallbackCurrent}</strong>,
          set from HQ.
        </p>
      ) : (
        <p className="hq-card__line">
          {family === "buylist"
            ? "No buylist change has been made from HQ yet — the editor below starts from Verity's recommended ladder."
            : "No policy change has been made from HQ yet — your store is running the policy it was set up with."}
        </p>
      )}
      {fallbackVersions.length > 0 && (
        <>
          <h3>Re-apply an earlier version</h3>
          <ul className="hq-trend">
            {fallbackVersions.map((v) => (
              <li key={v}>
                <span>Version {v}</span>
                {v !== fallbackCurrent && (
                  <button
                    type="button"
                    className="hq-btn hq-btn--small"
                    disabled={submitting}
                    onClick={() => setPendingVersion(v)}
                  >
                    Re-apply
                  </button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {confirmBlock}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Preview renderers for the v2 sections (contract 8.3 / section 9). */
/* Everything renders as posted; a section the estate did not        */
/* compute says so, never renders as zero effect.                    */
/* ------------------------------------------------------------------ */

function NotComputedLine({ label, note }) {
  return (
    <p className="hq-card__line">
      {label}: not computed for this preview
      {note ? ` — ${note}` : ""}
    </p>
  );
}

export function PreviewSections({ preview }) {
  if (!isPlainObject(preview)) return null;
  const gov = isPlainObject(preview.governance) ? preview.governance : null;
  const sv = isPlainObject(preview.stock_velocity) ? preview.stock_velocity : null;
  const buylist = isPlainObject(preview.buylist) ? preview.buylist : null;

  const govBits = [];
  if (gov && gov.computed !== false) {
    if (gov.move_cap_pct != null) govBits.push(`move cap ${gov.move_cap_pct}%`);
    if (gov.capped_moves != null) govBits.push(`${gov.capped_moves} moves capped`);
    if (gov.approval_band_pct != null) {
      govBits.push(`approval band ${gov.approval_band_pct}% (${gov.approval_band_mode ?? "flag"})`);
    }
    if (gov.above_band != null) govBits.push(`${gov.above_band} above the band`);
    if (gov.held_for_approval != null) govBits.push(`${gov.held_for_approval} held for approval`);
    if (gov.frozen_products != null) govBits.push(`${gov.frozen_products} frozen by a freeze window`);
  }
  const govWindows = gov && Array.isArray(gov.freeze_windows) ? gov.freeze_windows : [];

  const svBits = [];
  if (sv && sv.computed !== false) {
    if (sv.stock_adjusted_up != null) svBits.push(`${sv.stock_adjusted_up} firmed by stock`);
    if (sv.stock_adjusted_down != null) svBits.push(`${sv.stock_adjusted_down} softened by stock`);
    if (sv.velocity_adjusted_up != null) svBits.push(`${sv.velocity_adjusted_up} firmed by sales pace`);
    if (sv.velocity_adjusted_down != null) svBits.push(`${sv.velocity_adjusted_down} drifted by sales pace`);
  }

  return (
    <>
      {gov &&
        (gov.computed === false ? (
          <NotComputedLine label="Change governance" note={gov.note} />
        ) : (
          <>
            <p className="hq-preview__head">Change governance</p>
            {govBits.length > 0 && <p className="hq-card__line">{govBits.join(" · ")}</p>}
            {govWindows.length > 0 && (
              <ul className="hq-trend">
                {govWindows.map((w, i) => (
                  <li key={i}>
                    <span>{w.note || "Freeze window"}</span>
                    <span>
                      {w.starts_at} → {w.ends_at}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </>
        ))}
      {sv &&
        (sv.computed === false ? (
          <NotComputedLine label="Stock & velocity" note={sv.note} />
        ) : (
          svBits.length > 0 && (
            <>
              <p className="hq-preview__head">Stock &amp; velocity</p>
              <p className="hq-card__line">{svBits.join(" · ")}</p>
            </>
          )
        ))}
      {buylist && buylist.computed === false && (
        <NotComputedLine label="Buylist" note={buylist.note} />
      )}
    </>
  );
}

/* The buylist family's dry-run preview (contract section 9): offers,
 * not shelf prices -- per product, the band and condition cell that
 * prices the buy, its cash and credit offers, and its provenance. */
export function BuylistPreview({ preview }) {
  if (!isPlainObject(preview)) return null;
  if (preview.computed === false) {
    return <NotComputedLine label="Buylist preview" note={preview.note} />;
  }
  const counts = isPlainObject(preview.counts) ? preview.counts : null;
  const bands = Array.isArray(preview.bands) ? preview.bands : [];
  const offers = Array.isArray(preview.offers) ? preview.offers : [];

  const countBits = [];
  if (counts) {
    const bits = [
      ["products", "products"],
      ["offered", "offered"],
      ["gated", "gated by stock"],
      ["no_offer", "no offer"],
    ];
    for (const [key, label] of bits) {
      if (counts[key] != null) countBits.push(`${counts[key]} ${label}`);
    }
  }

  return (
    <div className="hq-preview">
      {countBits.length > 0 && <p className="hq-card__line">{countBits.join(" · ")}</p>}
      {bands.length > 0 && (
        <ul className="hq-trend">
          {bands.map((b, i) => {
            const nums = ["products", "offered", "gated", "no_offer"]
              .filter((k) => b[k] != null)
              .map((k) => `${b[k]} ${k.replaceAll("_", " ")}`);
            return (
              <li key={b.name ?? i}>
                <span>{b.name ?? `Band ${i + 1}`}</span>
                <span>{nums.join(" · ")}</span>
              </li>
            );
          })}
        </ul>
      )}
      {offers.length > 0 && (
        <>
          <p className="hq-preview__head">Offers</p>
          <ul className="hq-trend">
            {offers.map((o, i) => (
              <li key={o.store_product_id ?? i}>
                <span>
                  {o.name ?? o.store_product_id}
                  {o.band ? ` · ${o.band}` : ""}
                  {o.condition ? ` · ${String(o.condition).replaceAll("_", " ")}` : ""}
                  {o.source === PROVENANCE_RECOMMENDED && (
                    <>
                      {" "}
                      <RecMark />
                    </>
                  )}
                  {o.source === PROVENANCE_CONFIRMED && (
                    <>
                      {" "}
                      <ConfirmedMark />
                    </>
                  )}
                </span>
                <span>
                  {o.cash_offer != null && `cash ${o.cash_offer}`}
                  {o.cash_pct != null && ` (${o.cash_pct}%)`}
                  {o.credit_offer != null && ` · credit ${o.credit_offer}`}
                  {o.credit_pct != null && ` (${o.credit_pct}%)`}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      {preview.currency && (
        <p className="hq-card__asof">Offers in {preview.currency}.</p>
      )}
    </div>
  );
}
