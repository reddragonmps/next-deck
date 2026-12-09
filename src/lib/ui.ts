import { toaster } from "@decky/api";
import { t } from "../i18n";
import type { SyncedPayload } from "../types";

export function errMsg(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function toast(body: string) {
  toaster.toast({ title: "Next Deck", body });
}

export function toastError(body: string) {
  toast(body);
}

export function toastSynced(info: SyncedPayload) {
  const body = info.rel
    ? info.ok
      ? t("notify.syncedLink", { pair: info.pair, rel: info.rel })
      : t("notify.failedLink", { pair: info.pair, rel: info.rel })
    : info.ok
      ? t("notify.synced", { pair: info.pair })
      : t("notify.failed", { pair: info.pair });
  toast(body);
}

export function formatLastSync(iso: string | null): string {
  if (!iso) return t("common.never");
  const date = new Date(iso);
  return isNaN(date.getTime()) ? iso : date.toLocaleString();
}
