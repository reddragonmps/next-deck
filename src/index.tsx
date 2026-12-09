import { definePlugin } from "@decky/api";
import { Content } from "./Content";
import { pluginIcon } from "./icons";
import { startGameTracking } from "./lib/gameSessions";
import { startSyncNotifications } from "./lib/notifications";

let stopGameTracking: (() => void) | undefined;
let stopSyncNotifications: (() => void) | undefined;

export default definePlugin(() => {
  stopGameTracking = startGameTracking();
  stopSyncNotifications = startSyncNotifications();
  return {
    name: "Next Deck",
    content: <Content />,
    icon: pluginIcon,
    alwaysRender: true,
    onDismount() {
      stopGameTracking?.();
      stopSyncNotifications?.();
    },
  };
});