import { addEventListener, removeEventListener } from "@decky/api";
import type { ConflictCountPayload } from "../types";
import { t } from "../i18n";
import { toast } from "./ui";

export function startConflictNotifications(): () => void {
  const listener = addEventListener<[info: ConflictCountPayload]>(
    "nextdeck/conflicts",
    (info) => { toast(t("notify.conflicts", { count: info.count })); },
  );
  return () => removeEventListener("nextdeck/conflicts", listener);
}