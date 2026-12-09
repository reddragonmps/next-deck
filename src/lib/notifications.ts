import { addEventListener, removeEventListener } from "@decky/api";
import type { SyncedPayload } from "../types";
import { toastSynced } from "./ui";

export function startSyncNotifications(): () => void {
  const listener = addEventListener<[info: SyncedPayload]>(
    "nextdeck/synced",
    (info) => { toastSynced(info); },
  );
  return () => removeEventListener("nextdeck/synced", listener);
}