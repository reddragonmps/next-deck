import { definePlugin } from "@decky/api";
import { Content } from "./Content";
import { pluginIcon } from "./icons";
import { startGameTracking } from "./lib/gameSessions";
import { startToastListeners } from "./lib/notifications";

export default definePlugin(() => {
  const stopGameTracking = startGameTracking();
  const stopToasts = startToastListeners();
  return {
    name: "Next Deck",
    content: <Content />,
    icon: pluginIcon,
    alwaysRender: true,
    onDismount() {
      stopGameTracking?.();
      stopToasts();
    },
  };
});