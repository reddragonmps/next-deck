import { addEventListener, removeEventListener } from "@decky/api";
import type { ConflictCountPayload, SyncedPayload } from "../types";
import { t } from "../i18n";
import { toast, toastSynced } from "./ui";

/** Every backend toast event, wired once: one subscription per event,
 * one cleanup function for all of them. */
export function startToastListeners(): () => void {
  const synced = addEventListener<[info: SyncedPayload]>(
    "nextdeck/synced", (info) => { toastSynced(info); },
  );
  const conflicts = addEventListener<[info: ConflictCountPayload]>(
    "nextdeck/conflicts",
    (info) => { toast(t("notify.conflicts", { count: info.count })); },
  );
  return () => {
    removeEventListener("nextdeck/synced", synced);
    removeEventListener("nextdeck/conflicts", conflicts);
  };
}