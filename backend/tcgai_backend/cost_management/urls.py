from django.urls import path
from . import views
from . import investigation_views
from . import insights_views
from . import stats_views
from . import sso
from . import verdicts
from . import alerts_views
from . import budget_audit
from . import hq_views

urlpatterns = [
    path('sso_login/', sso.sso_login, name='sso_login'),
    path('get_cost/', views.get_cost, name='get_cost'),
    path('get_tokens/', views.get_tokens, name='get_cost'),
    path('log_message/', views.log_message, name='log_message'),
    path('log_attribution/', views.log_attribution, name='log_attribution'),
    path('log_cart_event/', views.log_cart_event, name='log_cart_event'),
    path('mark_probe/', views.mark_probe, name='mark_probe'),
    path('log_advisor_telemetry/', views.log_advisor_telemetry, name='log_advisor_telemetry'),
    path('budget_audit/', budget_audit.budget_audit, name='budget_audit'),
    path('get_messages/', views.get_messages, name='get_messages'),
    path('get_chat_ids/', views.get_chat_ids, name='get_chat_ids'),
    path('chat_outcomes_by_month/', views.chat_outcomes_by_month, name='chat_outcomes_by_month'),
    path('chat_intents_v3_by_month/', views.chat_intents_v3_by_month, name='chat_intents_v3_by_month'),
    path('unknown_review_queue/', views.unknown_review_queue, name='unknown_review_queue'),
    path('low_score_export/', views.low_score_export, name='low_score_export'),
    path('get_messages_by_chat_id/<str:chat_id>/', views.get_messages_by_chat_id, name='get_messages_by_chat_id'),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("auth-check/", views.auth_check, name="auth_check"),
    path('evaluate_chat/', views.evaluate_chat, name="evaluate_chat"),
    path('batch_evaluate/', views.batch_evaluate, name="batch_evaluate"),
    path('get_avg_eval_score/', views.get_avg_eval_score, name="get_avg_eval_score"),
    path('get_avg_tokens_in/', views.get_avg_tokens_in, name="get_avg_tokens_in"),
    path('get_avg_tokens_out/', views.get_avg_tokens_out, name="get_avg_tokens_out"),
    path('get_avg_conversations_per_day/', views.get_avg_conversations_per_day, name="get_avg_conversations_per_day"),
    path('flag_chat/', investigation_views.flag_chat, name='flag_chat'),
    path('insights_summary/', insights_views.insights_summary, name='insights_summary'),
    path('report_recommendations/', insights_views.report_recommendations, name='report_recommendations'),
    path('monthly_stats/', stats_views.monthly_stats, name='monthly_stats'),
    path('get_model_rates/', stats_views.model_rates, name='get_model_rates'),
    path('config/', views.get_config, name='config'),
    path('shops/', views.get_shops, name='shops'),
    path('get_usage_by_key/', stats_views.usage_by_key, name='get_usage_by_key'),
    path('llm-spend-by-product/', stats_views.llm_spend_by_product, name='llm_spend_by_product'),
    path('cost_reconciliation/', stats_views.cost_reconciliation, name='cost_reconciliation'),
    path('commercial_impact/', stats_views.commercial_impact, name='commercial_impact'),
    path('commercial_impact/orders/', stats_views.commercial_impact_orders, name='commercial_impact_orders'),
    path('accuracy/', stats_views.accuracy, name='accuracy'),
    path('accuracy/chats/', stats_views.accuracy_chats, name='accuracy_chats'),
    path('cart_funnel/', stats_views.cart_funnel, name='cart_funnel'),
    path('cache_economics/', stats_views.cache_economics, name='cache_economics'),
    path('verdicts/', verdicts.verdict_cards, name='verdicts'),
    path('alert_rules/', alerts_views.alert_rules, name='alert_rules'),
    path('alert_rules/<int:rule_id>/', alerts_views.alert_rule_detail, name='alert_rule_detail'),
    path('alert_firings/<int:firing_id>/acknowledge/', alerts_views.alert_firing_acknowledge, name='alert_firing_acknowledge'),
    path('hq/morning_glance/', hq_views.morning_glance, name='hq_morning_glance'),
    path('hq/ingest_snapshot/', hq_views.ingest_snapshot, name='hq_ingest_snapshot'),
    path('hq/policy_intents/', hq_views.policy_intents, name='hq_policy_intents'),
    path('hq/policy_state/', hq_views.policy_state, name='hq_policy_state'),
    path('hq/policy_intents/mine/', hq_views.policy_intents_mine, name='hq_policy_intents_mine'),
    path('hq/policy_intents/<int:intent_id>/', hq_views.policy_intent_detail, name='hq_policy_intent_detail'),
    path('hq/policy_intents/<int:intent_id>/result/', hq_views.policy_intent_result, name='hq_policy_intent_result'),
    path('preferences/', alerts_views.preferences, name='preferences'),
    path('preferences/<str:key>/', alerts_views.preference_detail, name='preference_detail'),
]
