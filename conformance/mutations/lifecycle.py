"""Build deliberate lifecycle contract violations and verify their detection."""

from __future__ import annotations

from pathlib import Path

from conformance.adapters.k210.collect import RUNTIME_SOURCE, collect
from conformance.mutations import experiment


MUTATIONS = {
    "unwind-render-before-transaction-finishes": (
        "return finish_callback(\n"
        "        runtime, runtime->descriptor->entry->render(&runtime->context, surface));",
        "return dispatch_result(\n"
        "        runtime, runtime->descriptor->entry->render(&runtime->context, surface),\n"
        "        &(const hk_app_event_t){.kind = HK_APP_EVENT_MEDIA});",
        {"pending-render-aborts-and-expires-surface-before-close",
         "render-time-at-budget-allows-close-after-batch-abort",
         "render-excess-budget-precedes-app-close", "render-clock-failure-precedes-app-close"},
    ),
    "accept-nonterminal-callback-result": (
        "return result == HK_PENDING ? HK_ERR_INVALID_STATE : result;",
        "return result;",
        {"pending-start-retires-without-running", "pending-event-is-a-terminal-callback-error",
         "pending-close-notification-still-retires", "pending-stop-still-retires",
         "pending-render-aborts-and-expires-surface-before-close"},
    ),
    "skip-timer-validation-on-app-close": (
        "if(result == HK_OK && event->kind == HK_APP_EVENT_TIMER)",
        "if(result == HK_OK && event->kind == HK_APP_EVENT_TIMER && !runtime->close_requested)",
        {"timer-overrun-before-requested-close", "timer-finish-clock-failure-before-requested-close",
         "timer-finish-clock-regression-before-requested-close"},
    ),
    "allow-event-sequence-wrap": (
        "if(runtime->event_sequence == UINT64_MAX - 1U)",
        "if(0U && runtime->event_sequence == UINT64_MAX - 1U)",
        {"event-sequence-exhaustion-keeps-terminal-notification"},
    ),
    "accept-claim-in-close-notification": (
        "return runtime->teardown_started || runtime->stage == HK_APP_STAGE_CLOSING;",
        "return runtime->teardown_started;",
        {"scope-deadline-spans-held-providers", "scope-clock-failure-denies-new-link",
         "scope-local-light-failure-leaves-display-and-link-reusable", "scope-expired-stop-still-retires-held-providers"},
    ),
    "skip-stop-after-start": (
        "if(runtime->start_entered && !runtime->stop_called)",
        "if(0U && runtime->start_entered && !runtime->stop_called)",
        {"start-failure", "switch-foreground"},
    ),
    "renew-teardown-deadline": (
        "    result = runtime->ops.cleanup(runtime->ops.user, runtime->teardown_deadline);",
        "    hk_deadline_t renewed = runtime->teardown_deadline;\n"
        "    (void)runtime->ops.deadline_after_us(runtime->ops.user, runtime->teardown_budget_us, &renewed);\n"
        "    result = runtime->ops.cleanup(runtime->ops.user, renewed);",
        {"expired-stop-keeps-retirement"},
    ),
    "ignore-wakeup-instance-identity": (
        "    if(token.context_generation != runtime->context_generation ||\n"
        "       token.epoch != runtime->active_epoch)\n"
        "        return HK_ERR_STALE_HANDLE;\n",
        "    /* Mutant omits the instance authority check. */\n",
        {"wakeup-rejects-other-instance-identity"},
    ),
    "ignore-wakeup-operation-value": (
        "if(entry->operation == token.operation && entry->value == token.value)",
        "if(entry->operation == token.operation)",
        {"wakeup-rejects-unregistered-value", "direct-wakeup-rejects-unregistered-value"},
    ),
    "retain-delivered-wakeup-operation": (
        "    if(wakeup_index < HK_APP_MAX_PENDING_WAKEUPS)\n"
        "        runtime->pending_wakeups[wakeup_index] = (hk_app_pending_wakeup_t){0};",
        "    (void)wakeup_index;",
        {"wakeup-rejects-replay-and-reissue-alias"},
    ),
}


def main() -> int:
    return experiment.main(__doc__, Path(__file__), RUNTIME_SOURCE,
                           lambda bundle, source: collect(bundle, source_overrides={RUNTIME_SOURCE: source}), MUTATIONS)


if __name__ == "__main__":
    raise SystemExit(main())
