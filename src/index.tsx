import { definePlugin } from "@decky/api";
import { Content } from "./Content";
import { pluginIcon } from "./icons";
import { startConflictNotifications } from "./lib/conflicts";
import { startGameTracking } from "./lib/gameSessions";
import { startSyncNotifications } from "./lib/notifications";

let stopGameTracking: (() => void) | undefined;
let stopSyncNotifications: (() => void) | undefined;
let stopConflictNotifications: (() => void) | undefined;

export default definePlugin(() => {
  stopGameTracking = startGameTracking();
  stopSyncNotifications = startSyncNotifications();
  stopConflictNotifications = startConflictNotifications();
  return {
    name: "Next Deck",
    content: <Content />,
    icon: pluginIcon,
    alwaysRender: true,
    onDismount() {
      stopGameTracking?.();
      stopSyncNotifications?.();
      stopConflictNotifications?.();
    },
  };
});