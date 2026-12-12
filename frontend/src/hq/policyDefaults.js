/* Recommended defaults for the HQ policy editor.
 *
 * ONE source for these numbers: the Shelf estate's
 * services/shelf/policy.py, recommended_defaults(), whose table is
 * printed as section 9.1 of the policy API contract
 * (docs/product/verity-shelf-policy-api-contract-2026-12-05.md in
 * verity-engine) -- a test on the estate side pins the document and
 * the code together. This module transcribes that function; if the
 * numbers ever disagree, policy.py wins and this file is the bug.
 *
 * Provenance discipline (contract section 9): every buylist cell
 * carries its source in the data. Exactly one cell is "confirmed" --
 * read off Ivan's BinderPOS screen on 2026-11-24: the > $100 band's
 * Near Mint cell (70% cash / 80% credit), that band's stock gate of
 * 10, and its overstocked toggle off. Every other value here is a
 * "recommended_default": Verity's best guess, shown to the owner
 * labelled as a recommendation, never as his store's actual
 * settings. The editor marks recommended values "Verity recommends"
 * wherever they appear.
 *
 * The standing defaults below the seed (REFERENCE_STANDING,
 * TRANSFORM_STANDING) are a different thing: what Shelf's
 * normalisation runs under when a policy body does not set the
 * field at all (policy.py normalize_policy / _norm_transform).
 * They are shown so an unset field never renders blank, and they
 * are labelled the same way in the editor: not the owner's setting.
 */

export const PROVENANCE_CONFIRMED = "confirmed";
export const PROVENANCE_RECOMMENDED = "recommended_default";

export const BUYLIST_CONDITIONS = [
  ["near_mint", "Near Mint"],
  ["lightly_played", "Lightly Played"],
  ["moderately_played", "Moderately Played"],
  ["heavily_played", "Heavily Played"],
  ["damaged", "Damaged"],
];

function cell(cash_pct, credit_pct, source = PROVENANCE_RECOMMENDED) {
  return { cash_pct, credit_pct, source };
}

function band(
  name,
  min_exclusive,
  max_inclusive,
  conditions,
  stock_gate,
  stock_gate_source,
  overstocked_source,
) {
  return {
    name,
    min_exclusive,
    max_inclusive,
    conditions,
    stock_gate,
    stock_gate_source,
    overstocked: false,
    overstocked_source,
  };
}

/* The buylist seed body (contract section 9.1): the ladder exactly
 * as recommended_defaults() returns it, with the family body's rule
 * name stated. Cash / credit are percentages of the card's
 * reference price, as strings, the body's own convention. */
export const BUYLIST_SEED_BODY = {
  rule: "buylist_ladder_v1",
  enabled: true,
  bands: [
    band("> $100", "100", null, {
      near_mint: cell("70", "80", PROVENANCE_CONFIRMED),
      lightly_played: cell("65", "75"),
      moderately_played: cell("58", "68"),
      heavily_played: cell("48", "58"),
      damaged: cell("38", "48"),
    }, 10, PROVENANCE_CONFIRMED, PROVENANCE_CONFIRMED),
    band("> $50", "50", "100", {
      near_mint: cell("65", "75"),
      lightly_played: cell("60", "70"),
      moderately_played: cell("53", "63"),
      heavily_played: cell("43", "53"),
      damaged: cell("33", "43"),
    }, 8, PROVENANCE_RECOMMENDED, PROVENANCE_RECOMMENDED),
    band("> $10", "10", "50", {
      near_mint: cell("60", "70"),
      lightly_played: cell("55", "65"),
      moderately_played: cell("48", "58"),
      heavily_played: cell("38", "48"),
      damaged: cell("28", "38"),
    }, 6, PROVENANCE_RECOMMENDED, PROVENANCE_RECOMMENDED),
    band("> $3", "3", "10", {
      near_mint: cell("50", "60"),
      lightly_played: cell("46", "56"),
      moderately_played: cell("40", "50"),
      heavily_played: cell("32", "42"),
      damaged: cell("22", "32"),
    }, 4, PROVENANCE_RECOMMENDED, PROVENANCE_RECOMMENDED),
    band("=< $3", "1.50", "3", {
      near_mint: cell("40", "50"),
      lightly_played: cell("36", "46"),
      moderately_played: cell("30", "40"),
      heavily_played: cell("22", "32"),
      damaged: cell("15", "25"),
    }, 20, PROVENANCE_RECOMMENDED, PROVENANCE_RECOMMENDED),
    band("=< $1.50", null, "1.50", {
      near_mint: cell("30", "40"),
      lightly_played: cell("27", "37"),
      moderately_played: cell("22", "32"),
      heavily_played: cell("16", "26"),
      damaged: cell("10", "20"),
    }, 50, PROVENANCE_RECOMMENDED, PROVENANCE_RECOMMENDED),
  ],
};

/* Stock & velocity seed (contract section 8.1 / 9.1): the three
 * terms, each with its switch and separate singles / sealed
 * scopes, exactly as recommended_defaults() returns them. */
export const STOCK_BEHAVIOUR_SEED = {
  scarcity_premium: {
    enabled: true,
    singles: { max_stock: 1, pct: "10" },
    sealed: { max_stock: 2, pct: "5" },
  },
  deep_stock_softening: {
    enabled: true,
    singles: { min_stock: 10, pct: "-5" },
    sealed: { min_stock: 6, pct: "-5" },
  },
  velocity_drift: {
    enabled: true,
    singles: {
      fast_window_days: 7,
      fast_min_units: 2,
      fast_pct: "0",
      slow_window_days: 90,
      slow_pct: "-5",
    },
    sealed: {
      fast_window_days: 14,
      fast_min_units: 1,
      fast_pct: "0",
      slow_window_days: 180,
      slow_pct: "-5",
    },
  },
};

/* Change-governance seed (contract section 8.2 / 9.1): move cap
 * 25%, approval band 20% in flag mode, no freeze windows. */
export const GOVERNANCE_SEED = {
  move_cap_pct: "25",
  approval_band_pct: "20",
  approval_band_mode: "flag",
  freeze_windows: [],
};

/* Standing defaults Shelf's normalisation applies when a pricing
 * body does not set the field (policy.py normalize_policy /
 * _norm_transform): the founding stores run at FX 1.43, a 14-day
 * freshness bar, a 4x jump factor, the mid market point, and a
 * transform of one open band at +0% with no rounding -- market x FX
 * and nothing else. */
export const REFERENCE_STANDING = {
  market_currency: "USD",
  market_point: "mid",
  fx_rate: "1.43",
  freshness_days: 14,
  jump_factor: "4",
};

export const TRANSFORM_STANDING = {
  bands: [{ max: null, pct: "0", adder: "0" }],
  rounding: "none",
};
