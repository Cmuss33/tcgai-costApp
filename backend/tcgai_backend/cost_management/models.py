from django.conf import settings
from django.db import models

class Cost(models.Model):
    name = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.name} - {self.amount} {self.currency}"

class Chat(models.Model):
    INVESTIGATION_STATUS_CHOICES = [
        ("unflagged", "Unflagged"),
        ("flagged", "Flagged"),
        ("resolved", "Resolved"),
    ]

    chat_id = models.CharField(max_length=255, primary_key=True)
    model = models.TextField()
    # Store attribution: the chatbot's Shopify domain for this conversation.
    # Sent by the chatbot in the log_message payload (separate chatbot change);
    # "" = unattributed (rows logged before the chatbot started sending it),
    # shown as "Unknown" in the dashboard. First write wins, like `model`.
    shop = models.CharField(max_length=255, db_index=True, default="")
    # Surface attribution: which product surface generated this row.
    # 'chat' = main chat widget (default for all pre-existing rows);
    # 'advisor' | 'curator' | 'narrative' | 'report' = synthetic IDs like
    # advisor_1699999999 logged by those surfaces via log_message.
    # First write wins, like `model` and `shop`.
    surface = models.CharField(max_length=32, db_index=True, default="chat")
    tokens_in = models.IntegerField(default=0)
    tokens_out = models.IntegerField(default=0)
    intent = models.TextField(default='NOT FOUND')
    timestamp = models.DateTimeField(auto_now_add=True)
    evaluation_score = models.IntegerField(null=True, blank=True)

    # Evaluator receipts (2026-10-15): why the score is what it is.
    # evaluation_score is the MEDIAN of the judge samples listed in
    # evaluation_samples; evaluation_justification is the median sample's
    # one-sentence rationale; evaluation_rubric_version tags which rubric
    # produced the score (scores from different rubric versions are not
    # trend-comparable). evaluation_history holds superseded scores
    # ([{score, rubric_version, graded_at}]) so a re-grade -- manual,
    # batch, or a bulk retro-grade -- never silently destroys the score
    # it replaced. All nullable: every pre-receipts row simply has none.
    evaluation_justification = models.TextField(null=True, blank=True)
    evaluation_samples = models.JSONField(null=True, blank=True)
    evaluation_rubric_version = models.CharField(max_length=16, null=True, blank=True)
    evaluation_at = models.DateTimeField(null=True, blank=True)
    evaluation_history = models.JSONField(null=True, blank=True)

    # Judge grounding (2026-11): the deterministic evidence the judge was
    # shown (eval_evidence.py -- per-turn products shown, self-retractions
    # detected in the bot's text, how the conversation ended) plus the
    # receipts of any score cap applied in code after the judge scored:
    # {judge_score, caps_applied: [{rule, cap}]}. evaluation_score is the
    # FINAL (possibly capped) score; the judge's own median survives in
    # evaluation_samples and as judge_score here, so a cap never silently
    # rewrites what the judge said. Null on every pre-grounding row.
    evaluation_evidence = models.JSONField(null=True, blank=True)

    # Outcome labels (2026-10-15): every conversation is categorized by how
    # far the shopper got -- purchased / cart_no_purchase / purchase_intent
    # / no_buying_intent -- derived in chat_outcomes.py from behaviour
    # records (AttributedOrder, CartEvent) first and, failing those, from
    # purchase-intent signals in the shopper's own messages. outcome_reason
    # is the receipt: the order id, the cart value, or the shopper's words
    # that earned the label, so a label can be audited like a score.
    # outcome_value/outcome_currency carry the money where the label has
    # one (influenced revenue for purchased, latest cart total for cart).
    # Null outcome = not yet labeled (pre-label rows, pre-backfill).
    OUTCOME_CHOICES = [
        ("purchased", "Purchased"),
        ("cart_no_purchase", "Added to cart, no purchase"),
        ("purchase_intent", "Purchase intent"),
        ("no_buying_intent", "No buying intent"),
    ]
    outcome = models.CharField(
        max_length=20, choices=OUTCOME_CHOICES, null=True, blank=True, db_index=True
    )
    outcome_reason = models.TextField(null=True, blank=True)
    outcome_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    outcome_currency = models.CharField(max_length=3, default="")
    outcome_at = models.DateTimeField(null=True, blank=True)
    outcome_signals = models.JSONField(
        null=True,
        blank=True,
        help_text="Every outcome signal that fired (purchased / cart / purchase_intent), each with its own receipt; the Chat Logs Intent column renders one icon per signal. outcome remains the single precedence bucket.",
    )
    intent_family = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="AI intent family: shopping / policy / service / sell_to_store / browsing. Set when the AI classifier labeled this chat; null for rules-only labels.",
    )
    intent_source = models.CharField(
        max_length=60,
        null=True,
        blank=True,
        help_text="What produced the intent classification: 'rules' or 'llm:<model>:<prompt version>' -- makes classifier drift visible instead of silent.",
    )

    # Taxonomy v3 stamps (2026-10-22, Intent Alignment Pack §6.3A):
    # a separate intent axis alongside the v2 outcome above, which is
    # preserved unchanged. intent_primary_v3 is the classifier's one
    # primary intent (16 canonical ids, taxonomy_version 2026-10-22.1);
    # secondary/subject/mission are JSON lists (secondary counts are
    # non-additive). outcome_v3 is the BEHAVIOURAL outcome axis
    # (purchased / cart_no_purchase / neither / not_observed), derived
    # from behaviour records only -- it never overwrites intent, and
    # intent never overwrites it. unknown_reason_v3 is set iff the
    # primary is unknown_unclassified. Human corrections live in
    # intent_primary_human_v3 and supersede the classifier stamp for
    # reporting (effective_intent_primary_v3) without erasing it.
    INTENT_V3_CHOICES = [
        ("product_lookup", "Product lookup"),
        ("recommendation_discovery", "Recommendation / discovery"),
        ("market_research", "Market research"),
        ("deck_help", "Deck help"),
        ("sell_trade", "Sell / trade"),
        ("store_policy", "Store policy"),
        ("grading_services", "Grading services"),
        ("store_events", "Store events"),
        ("store_info_contact", "Store info / contact"),
        ("order_tracking", "Order tracking"),
        ("post_purchase_service", "Post-purchase service"),
        ("account_service", "Account service"),
        ("cart_checkout_assistance", "Cart / checkout assistance"),
        ("out_of_bounds_or_manipulation", "Out of bounds / manipulation"),
        ("no_clear_intent", "No clear intent"),
        ("unknown_unclassified", "Unknown — unclassified"),
    ]
    intent_primary_v3 = models.CharField(
        max_length=40, choices=INTENT_V3_CHOICES, null=True, blank=True, db_index=True
    )
    intent_secondary_v3 = models.JSONField(null=True, blank=True)
    intent_confidence_v3 = models.FloatField(null=True, blank=True)
    intent_classifier_version_v3 = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="Taxonomy version the v3 stamp was made under (2026-10-22.1).",
    )
    intent_source_v3 = models.CharField(
        max_length=60,
        null=True,
        blank=True,
        help_text="What produced the v3 stamp: 'rules:v3' or 'llm:<model>:v3' -- verify backfills by reading these stamps, never by job status.",
    )
    subject_v3 = models.JSONField(null=True, blank=True)
    mission_v3 = models.JSONField(null=True, blank=True)
    surface_v3 = models.CharField(
        max_length=16,
        choices=[("chat", "Chat"), ("curator", "Curator")],
        default="chat",
        db_index=True,
    )
    unknown_reason_v3 = models.CharField(max_length=40, null=True, blank=True)
    outcome_v3 = models.CharField(
        max_length=20,
        choices=[
            ("purchased", "Purchased"),
            ("cart_no_purchase", "Added to cart, no purchase"),
            ("neither", "Neither"),
            ("not_observed", "Not observed"),
        ],
        null=True,
        blank=True,
        db_index=True,
    )
    intent_v3_at = models.DateTimeField(null=True, blank=True)
    intent_primary_human_v3 = models.CharField(
        max_length=40, choices=INTENT_V3_CHOICES, null=True, blank=True
    )
    intent_correction_source_v3 = models.CharField(max_length=120, blank=True, default="")
    intent_corrected_at_v3 = models.DateTimeField(null=True, blank=True)

    @property
    def effective_intent_primary_v3(self):
        """The v3 primary used for reporting: a human correction
        supersedes the classifier stamp, which stays on the row."""
        return self.intent_primary_human_v3 or self.intent_primary_v3

    # ENG-149/150: a scripted caller pinging the live chat endpoint with the
    # same message on a schedule (a fresh chat_id each time) is not a real
    # conversation. Set by the `flag_automated_chats` management command,
    # which flags chats whose opening message matches an hourly spike of
    # identical text across many different chat_ids -- exactly this bot's
    # signature, not something a genuine batch of shoppers produces. Excluded
    # from conversation counts and AI-generated insights (see month_utils.py's
    # real_chats()) so a bot can no longer skew either. Manually editable in
    # the admin for the rare misclassification.
    likely_automated = models.BooleanField(default=False, db_index=True)

    # Plan 10 (AOP probe verification): a conversation the AOP itself
    # created by replaying a fixed issue's original shopper prompt against
    # the live store to verify the fix. Not shopper demand -- excluded from
    # conversation counts, insights, and conversion denominators via
    # month_utils.real_chats(), same as likely_automated. Set at runtime by
    # the mark_probe ingestion endpoint the moment a probe completes (the
    # heuristic identification in probe_chats.py remains for probes nobody
    # announced). Manually editable in the admin for the rare
    # misclassification.
    is_probe = models.BooleanField(default=False, db_index=True)
    probe_marked_at = models.DateTimeField(null=True, blank=True)

    investigation_status = models.CharField(
        max_length=20,
        choices=INVESTIGATION_STATUS_CHOICES,
        default="unflagged",
    )
    flag_reason = models.TextField(blank=True, default="")
    flagged_at = models.DateTimeField(null=True, blank=True)
    flagged_by = models.CharField(max_length=150, blank=True, default="")
    github_issue_number = models.IntegerField(null=True, blank=True)
    github_issue_url = models.URLField(blank=True, default="")
    linear_issue_id = models.CharField(max_length=64, blank=True, default="")
    linear_issue_url = models.URLField(blank=True, default="")
    flag_error = models.TextField(blank=True, default="")

    def __str__(self):
        return self.chat_id


class InsightsSnapshot(models.Model):
    """One stored `report_insights` result per calendar month.

    The current month's row is upserted on each fresh generation; once the
    month rolls over the row is never touched again (frozen automatically).
    """
    month = models.DateField(unique=True)  # first day of the month covered
    payload = models.JSONField()
    conversations_analyzed = models.IntegerField(default=0)
    generated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return f"InsightsSnapshot {self.month:%Y-%m}"


class CostMethodologyChange(models.Model):
    """A dated, human-maintained log of anything that can move the
    cost/conversation numbers WITHOUT a real change in customer-facing
    behavior -- a pricing/scoping bug fix, a new LLM call site added to a
    surface, a config change, a traffic incident. Consulted when reviewing
    cost moves, so a delta can be lined up with a known change on this
    date instead of inventing a cause -- the same discipline
    insights_views.report_insights already applies to conversation counts
    (see _build_prompt's grounding instruction).

    Add an entry here whenever you ship something that could move these
    numbers on its own -- this is a process step, not something automation
    can infer. See the "Why did cost move?" section of CLAUDE.md."""

    CATEGORY_CHOICES = [
        ("measurement_fix", "Measurement fix"),
        ("new_feature", "New feature"),
        ("config_change", "Config change"),
        ("incident", "Incident"),
    ]

    date = models.DateField(db_index=True)
    description = models.TextField()
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date:%Y-%m-%d} [{self.category}] {self.description[:60]}"


#TODO: use a unique message_id gotten from claude instead of djagno's
class Message(models.Model):
    chat = models.ForeignKey(Chat, on_delete=models.CASCADE, to_field='chat_id')
    content = models.TextField()
    llm_formatted_message = models.TextField()
    returned_content = models.TextField()
    llm_formatted_returned_message = models.TextField()
    tokens_in = models.IntegerField()
    tokens_out = models.IntegerField()
    # Real, billed prompt-cache token counts from Anthropic's own usage
    # object -- previously not sent by the chatbot at all (ENG-148), so
    # tokens_in/cost here silently excluded every cache-hit turn's true
    # token usage. Default 0 so historical rows (and any sender that hasn't
    # deployed the fix yet) don't need a backfill to remain valid.
    cache_creation_tokens = models.IntegerField(default=0)
    cache_read_tokens = models.IntegerField(default=0)
    model = models.TextField()
    products_shown = models.JSONField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Message in Chat {self.chat.chat_id}"


class AttributedOrder(models.Model):
    """Revenue the upstream chatbot attributes to one of its conversations.

    Ingested via POST /api/cost/log_attribution/ (fire-and-forget, same
    unauthenticated shape as log_message/), emitted by the chatbot's
    AttributionService.createAttribution when its ENG-161 pipeline scores an
    order. Powers the C5 commercial-impact panel: chat-influenced revenue
    against AI spend, in Rufus-style plain numbers.

    The join key is OrderAttribution.agentSessionId == Chat.chat_id (the
    chatbot posts its conversation_id as chat_id). `chat` stays nullable:
    attribution can arrive for a chat_id that was never logged (e.g. logging
    disabled for that turn), and that must not lose the revenue row --
    commercial_impact surfaces those rows as `unlinked_orders` (a canary for
    join-key drift).
    """

    chat = models.ForeignKey(
        Chat, null=True, blank=True, on_delete=models.SET_NULL,
        to_field="chat_id", related_name="attributed_orders",
    )
    chat_id_raw = models.CharField(max_length=255, db_index=True)
    shop = models.CharField(max_length=255, db_index=True, default="")
    order_id = models.CharField(max_length=255)
    attribution_type = models.CharField(max_length=20, default="influenced")
    # Influenced revenue = recommended (main + add-on) revenue at price paid
    # after discounts, per ENG-161. Excludes shipping/tax by construction.
    influenced_revenue = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    order_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="USD")
    order_created_at = models.DateTimeField(null=True, blank=True, db_index=True)
    surfaces = models.JSONField(null=True, blank=True)
    influence_score = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Webhook replays must be idempotent: the same order scored twice
            # updates the row instead of double-counting revenue.
            models.UniqueConstraint(
                fields=["shop", "order_id"], name="unique_shop_order_attribution"
            ),
        ]
        ordering = ["-order_created_at"]

    def __str__(self):
        return f"{self.shop} order {self.order_id} -> chat {self.chat_id_raw}"


class AdvisorTelemetry(models.Model):
    """Per-advisor-run budget telemetry emitted by the chatbot's Sales Advisor.

    Ingested via POST /api/cost/log_advisor_telemetry/ (fire-and-forget, same
    unauthenticated shape as log_attribution/), emitted next to the chatbot's
    `advisor_shown` events on both surfaces (chat, ai_curator). Powers the C6
    budget-compliance audit: the C2 "Audit advisor budget compliance" mission
    checks that the advisor's BUDGET CONSTRAINT RULE (hero pick at or below
    the shopper's stated budget) holds in production.

    The join key is chatbot conversation_id == Chat.chat_id (posted as
    chat_id). `chat` stays nullable: telemetry can arrive for a chat_id that
    was never logged, and that must not lose the row -- the budget audit
    surfaces those rows as `unlinked_telemetry`, a canary for join-key drift
    (same discipline as C5's unlinked_orders).

    `stated_budget` is null when the shopper stated no budget or the parse was
    ambiguous -- the chatbot never guesses. The audit treats null budget as
    "unknown", never as a violation.
    """

    SURFACE_CHOICES = [("chat", "Chat"), ("ai_curator", "AI Curator")]

    chat = models.ForeignKey(
        Chat, null=True, blank=True, on_delete=models.SET_NULL,
        to_field="chat_id", related_name="advisor_telemetry",
    )
    chat_id_raw = models.CharField(max_length=255, db_index=True)
    shop = models.CharField(max_length=255, db_index=True, default="")
    surface = models.CharField(max_length=20, choices=SURFACE_CHOICES, default="chat")
    stated_budget = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, default="USD")
    # [{key, title, price, is_hero}] in advisor order; hero is picks[0].
    picks = models.JSONField(default=list)
    emitted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Re-emits of the same advisor run are idempotent: the natural
            # dedupe key (chat_id, surface, emitted_at) updates the row.
            models.UniqueConstraint(
                fields=["chat_id_raw", "surface", "emitted_at"],
                name="unique_advisor_telemetry_emit",
            ),
        ]
        indexes = [
            models.Index(fields=["shop", "created_at"]),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.shop} {self.surface} telemetry -> chat {self.chat_id_raw}"


class CartEvent(models.Model):
    """One add-to-cart event against an AI storefront session.

    Ingested via POST /api/cost/log_cart_event/ (fire-and-forget, same
    unauthenticated shape as log_attribution/), emitted by the chatbot
    whenever a shopper with an active PendingAttribution session adds to
    cart -- either the P4 draft-cart confirm in chat (`p4_chat`) or a theme
    Add button the widget's cart interceptor observes (`storefront`).
    Powers the cart funnel (Step 3): shopping sessions -> sessions with a
    cart event -> sessions with an attributed order.

    The session join key is the chatbot's PendingAttribution session id,
    posted as `session_id`; `conversation_id` is the conversation UUID
    (== Chat.chat_id) when the session has one, null for search-only
    sessions -- the row still counts toward that session's funnel step.
    `occurred_at` is the chatbot-side event time and part of the dedupe
    key: the chatbot retries emits up to 3x, and a redelivery carries the
    identical occurred_at, so update_or_create on the natural key absorbs
    it instead of double-counting the funnel.

    `surface` (AI Curator redesign, PR 3) records which surface produced
    the add -- ``chat``, ``ai_curator`` or ``storefront`` -- so reporting
    can split curator vs chat without re-deriving it from `source`.
    `is_bundle` preserves the chatbot's bundle marker for curator bundle
    adds.
    """

    SOURCE_CHOICES = [("p4_chat", "P4 Chat"), ("storefront", "Storefront")]

    # Which product surface produced the add. Distinct from `source`
    # (the transport/mechanism: chat draft-cart vs theme interceptor):
    # `surface` is the attribution surface used for the curator-vs-chat
    # reporting split. Legacy rows (created before this field existed)
    # default to "storefront"; new emitters that omit `surface` are
    # mapped from `source` at ingest (p4_chat -> chat,
    # storefront -> storefront) so old emitters keep working unchanged.
    SURFACE_CHOICES = [
        ("chat", "Chat"),
        ("ai_curator", "AI Curator"),
        ("storefront", "Storefront"),
    ]
    # Ingest default when the payload omits `surface`.
    SOURCE_TO_SURFACE = {"p4_chat": "chat", "storefront": "storefront"}

    shop = models.CharField(max_length=255, db_index=True, default="")
    session_id = models.CharField(max_length=255, db_index=True)
    conversation_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    surface = models.CharField(
        max_length=32, choices=SURFACE_CHOICES, default="storefront", db_index=True
    )
    # Bundle marker sent by the chatbot for curator bundle adds
    # (primary + protection bundle bar). False for ordinary adds and
    # for legacy emitters that never send it.
    is_bundle = models.BooleanField(default=False)
    # [{variant_id, quantity, price}] as sent by the chatbot; price in shop
    # currency units. Kept verbatim -- the funnel only needs the event and
    # its cart_value, item detail is for later drill-down.
    items = models.JSONField(default=list)
    cart_value = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default="USD")
    occurred_at = models.DateTimeField(db_index=True)
    # Received timestamp (row creation), distinct from occurred_at.
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Chatbot emit retries are idempotent: a redelivery of the same
            # event (same shop/session/source/occurred_at) updates the row
            # instead of double-counting the funnel.
            models.UniqueConstraint(
                fields=["shop", "session_id", "source", "occurred_at"],
                name="unique_cart_event_delivery",
            ),
        ]
        indexes = [
            models.Index(fields=["shop", "occurred_at"]),
        ]
        ordering = ["-occurred_at"]

    def __str__(self):
        return f"{self.shop} cart {self.source} session {self.session_id} @ {self.occurred_at}"


class AlertRule(models.Model):
    """C4a: an operator-configured alert rule. Thresholds live in the DB so
    they are editable from the dashboard settings surface without a deploy.

    Threshold units depend on rule_type:
      cost_per_conversation -- USD/conversation; breach when cost > threshold
      spend_anomaly          -- multiple of trailing baseline; breach when
                                month-to-date spend > expected * threshold
      cache_hit_rate_drop    -- percentage points; breach when the cache
                                savings_pct falls > threshold vs last month
      eval_score_drop        -- absolute score points; breach when the avg
                                evaluation score falls > threshold vs last month
    """

    RULE_TYPES = [
        ("cost_per_conversation", "Cost per conversation above $X"),
        ("spend_anomaly", "Spend anomaly vs trailing baseline"),
        ("cache_hit_rate_drop", "Cache savings-rate drop"),
        ("eval_score_drop", "Eval score drop"),
    ]

    rule_type = models.CharField(max_length=32, choices=RULE_TYPES, db_index=True)
    name = models.CharField(max_length=255)
    threshold = models.FloatField()
    cooldown_hours = models.IntegerField(default=24)
    enabled = models.BooleanField(default=True, db_index=True)
    # Rising-edge state: True while the metric is currently breaching, so the
    # evaluator fires once per breach episode (plus the cooldown backstop).
    breached = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["rule_type", "name"]

    def __str__(self):
        state = "breaching" if self.breached else "ok"
        return f"AlertRule {self.name} [{self.rule_type} > {self.threshold}] ({state})"


class AlertFiring(models.Model):
    """C4a: one fired alert -- the durable history behind "fire once per
    breach". acknowledged_at tracks the operator's dismissal (C4b visible
    memory); the most recent firing per rule also drives the cooldown."""

    rule = models.ForeignKey(AlertRule, on_delete=models.CASCADE, related_name="firings")
    fired_at = models.DateTimeField(auto_now_add=True, db_index=True)
    metric_value = models.FloatField(null=True, blank=True)
    headline = models.TextField()
    evidence = models.JSONField(null=True, blank=True)  # C1-idiom stat citations
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-fired_at"]

    def __str__(self):
        return f"AlertFiring {self.rule.name} @ {self.fired_at:%Y-%m-%d %H:%M}"


class OperatorPreference(models.Model):
    """C4b: visible preference memory. Single-operator app, so preferences
    are keyed by name, shown on the dashboard settings surface, and editable
    / deletable there -- never silent cookies. Known keys: dashboard_month
    (last viewed YYYY-MM)."""

    key = models.CharField(max_length=64, unique=True)
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"OperatorPreference {self.key}"


class AnthropicCostArchiveDay(models.Model):
    """One day of Anthropic BILLED LLM spend, archived into our own
    database by the sync_anthropic_archive management command (see
    anthropic_archive.py) -- one row per (day, key group, model).

    Why this exists (Prof's ruling, 2026-12-03): the billed figures behind
    every cost view in this app were, until now, fetched LIVE from
    Anthropic's Admin API on every request (stats_views._build_stats) --
    nothing was stored, so anything Anthropic stops returning (a retired
    key's history, a report window closing) would be lost to us. The
    LEGACY_MONTHLY_SPEND table in stats_views is the scar tissue from
    exactly that happening once already (Jun-Sep 2026). This table is the
    durable copy: once a day is archived here, our per-product LLM spend
    history back to 2026-06-01 no longer depends on Anthropic keeping the
    reports available.

    billed_usd is Anthropic's billed cost for the row's traffic, derived
    the same way AnthropicAdapter.get_cost derives it: the cost_report's
    billed amounts become per-model $/token rates (get_model_rates), and
    each key's usage_report token counts are priced at those rates. It is
    an allocation of the real billed total by key share -- cost_report
    itself cannot be grouped by api_key_id -- not a second, invented
    figure. The token columns are the usage_report counts the billed
    figure was priced from, kept beside it so the row can be re-priced
    and audited without another API call.

    key_group is the env-configured key list the day's API key belongs to
    (see anthropic_archive.key_group_ids): 'chatbot' (the chatbot's keys),
    'app' (the AOP/loop key list), 'costapp' (this app's judge keys). The
    product mapping lives in anthropic_archive.KEY_GROUP_PRODUCT --
    chatbot -> shopper; app and costapp -> ops.
    """

    KEY_GROUP_CHOICES = [
        ("chatbot", "Chatbot keys"),
        ("app", "App / AOP loop keys"),
        ("costapp", "Cost app (judge) keys"),
    ]

    day = models.DateField(db_index=True)
    key_group = models.CharField(max_length=16, choices=KEY_GROUP_CHOICES)
    # Date-suffix-normalized model id ("claude-sonnet-5", never
    # "claude-sonnet-5-20251001") -- the same normalization the adapter's
    # rate derivation applies, so archive rows join cleanly to rates.
    model = models.CharField(max_length=128)
    billed_usd = models.DecimalField(max_digits=12, decimal_places=6)
    uncached_input_tokens = models.BigIntegerField(default=0)
    output_tokens = models.BigIntegerField(default=0)
    cache_creation_tokens = models.BigIntegerField(default=0)
    cache_read_tokens = models.BigIntegerField(default=0)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "key_group", "model"],
                name="anthropic_archive_day_group_model_uniq",
            )
        ]
        ordering = ["day", "key_group", "model"]

    def __str__(self):
        return f"AnthropicCostArchiveDay {self.day} {self.key_group} {self.model} ${self.billed_usd}"


class StorePlan(models.Model):
    """A store's Verity plan, as recorded for the Verity HQ plan line.

    The HQ/Ops split spec (verity-engine
    docs/product/verity-hq-ops-split-spec-2026-12-03.md) gives the owner
    exactly one billing fact: the plan as one plain line. This record is
    that line's source -- a record only, with no billing integration and
    no charging. A row exists only where a plan has actually been agreed
    and verified; a store with no row keeps HQ's honest "not recorded"
    line. ``source`` names where the agreement is evidenced and
    ``recorded_date`` when this record was made, so the line an owner
    sees can always be traced back to the agreement behind it.
    """

    shop = models.CharField(max_length=255, unique=True)
    plan_name = models.CharField(max_length=128)
    price_cad = models.DecimalField(max_digits=8, decimal_places=2)
    # Owner-terms cadence label ("month"): the line renders
    # "CA$<price>/<cadence>".
    cadence = models.CharField(max_length=32, default="month")
    source = models.CharField(max_length=512)
    recorded_date = models.DateField()

    class Meta:
        ordering = ["shop"]

    def __str__(self):
        return f"StorePlan {self.shop} {self.plan_name} CA${self.price_cad}/{self.cadence}"


class ProductOutcomeSnapshot(models.Model):
    """A dated, sourced outcome measurement for one product at one store.

    Pulse and Shelf outcomes are produced in the Verity catalogue /
    pricing estate, not in this app, and this app has no live read path
    into that estate. HQ therefore renders product outcomes from these
    snapshot records: a publisher (a measurement job, or a person
    recording a verified measurement) writes a snapshot carrying the
    figures, the date they were measured (``as_of``) and where they came
    from (``source``), and the Morning Glance renders the latest one
    per (store, product) WITH its as-of date on the owner screen. A
    store/product with no snapshot keeps HQ's honest "not running"
    panel -- the endpoint never invents a figure and never presents a
    measurement as live: the as-of date is part of the payload and the
    rendered card.

    ``metrics`` is a JSON object of owner-altitude figures only (counts
    and percentages an owner may see). Internal numbers -- costs,
    tokens, per-chat grades, model detail -- must never be written into
    a snapshot; the HQ payload scan test pins the endpoint boundary.

    The "policy" product is the odd one out: it is not a glance panel.
    It carries the store's current Shelf policy state (both families'
    current versions and history, per the policy API contract's
    section 10) as posted by the estate publisher, and the Prices
    page's policy editor reads it through its own owner endpoint --
    the glance never selects it.
    """

    PRODUCT_CHOICES = [
        ("pulse", "Pulse"),
        ("shelf", "Shelf"),
        ("backoffice", "Backoffice"),
        ("policy", "Policy state"),
    ]

    shop = models.CharField(max_length=255)
    product = models.CharField(max_length=16, choices=PRODUCT_CHOICES)
    as_of = models.DateField()
    source = models.CharField(max_length=512)
    metrics = models.JSONField(default=dict)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "product", "as_of"],
                name="outcome_snapshot_shop_product_date_uniq",
            )
        ]
        ordering = ["shop", "product", "-as_of"]

    def __str__(self):
        return f"ProductOutcomeSnapshot {self.shop} {self.product} as of {self.as_of}"


class StoreOwner(models.Model):
    """An owner login account, bound to exactly one store.

    The HQ/Ops split gives each owner a view of their own store only.
    A user with a StoreOwner row is an owner account: on the HQ surface
    it is flattened to its store -- no store picker, and a ?shop=
    naming another store is ignored in favour of its own. A user with
    no StoreOwner row is an internal (Verity) login and keeps the
    all-stores behaviour. The mapping is the whole mechanism: creating
    the row is what makes an account an owner account, and provisioning
    goes through the create_store_owner management command so an
    account can be prepared with an unusable password until the owner
    is handed real credentials.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="store_owner",
    )
    shop = models.CharField(max_length=255, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["shop"]

    def __str__(self):
        return f"StoreOwner {self.user} -> {self.shop}"


class PolicyIntent(models.Model):
    """An owner's pricing-policy intent, recorded by HQ for the estate.

    The Shelf estate's policy API stays private to the Verity host --
    HQ gains no connection to it and it gains no inbound surface.
    Instead the channel is store-and-forward through this table: an
    owner (or an internal login acting for a store) records an intent
    on the HQ Prices page; the estate's poller fetches pending intents
    over the machine-token channel, executes each against the store's
    Shelf estate (dry-run / apply / re-apply of a prior version), and
    posts the outcome back. HQ renders what the estate posts --
    previews and receipts are owner terms by construction on the
    estate side (policy API contract section 4) and are never
    recomputed here.

    ``candidate`` is the full policy body for dry_run / apply (the
    estate contract's section 3 shape), or, for reapply, an object
    naming the source version ({"version": n}). ``result`` is the
    payload the estate posts back -- a preview, an apply receipt, or
    an error detail -- and is written exactly once: the first result
    posted wins, so a poller re-posting after a crash can never
    double-apply or overwrite the recorded outcome.

    ``family`` is the policy family the intent belongs to (contract
    v2 addendum section 9): "pricing" (the sell-side policy, the
    default -- every intent recorded before the family existed is a
    pricing intent) or "buylist" (the store's buying ladder, its own
    version line on the estate). The families never mix: a pricing
    candidate is a pricing body, a buylist candidate is the ladder,
    and the estate poller routes on this field.
    """

    KIND_CHOICES = [
        ("dry_run", "Dry run"),
        ("apply", "Apply"),
        ("reapply", "Re-apply"),
    ]

    FAMILY_CHOICES = [
        ("pricing", "Pricing"),
        ("buylist", "Buylist"),
    ]

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    shop = models.CharField(max_length=255, db_index=True)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    family = models.CharField(
        max_length=16, choices=FAMILY_CHOICES, default="pricing"
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="policy_intents",
    )
    change_note = models.TextField(blank=True, default="")
    candidate = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default="pending"
    )
    result = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"PolicyIntent #{self.pk} {self.shop} {self.kind} ({self.status})"
