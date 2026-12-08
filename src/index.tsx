import { definePlugin } from "@decky/api";
import { Content } from "./Content";
import { pluginIcon } from "./icons";

export default definePlugin(() => ({
  name: "Next Deck",
  content: <Content />,
  icon: pluginIcon,
  alwaysRender: true,
}));
