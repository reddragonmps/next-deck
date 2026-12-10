import { setGameRunning } from "../backend";

interface LifetimeNotification {
  unAppID: number;
  nInstanceID: number;
  bRunning: boolean;
}

interface Unregisterable {
  unregister(): void;
}

export function startGameTracking(): (() => void) | undefined {
  const sessions = window.SteamClient?.GameSessions;
  if (!sessions
      || typeof sessions.RegisterForAppLifetimeNotifications !== "function") {
    return undefined;
  }
  let net = 0;
  let lastPushed: boolean | undefined;
  let sub: Unregisterable | undefined;
  try {
    sub = sessions.RegisterForAppLifetimeNotifications((n: LifetimeNotification) => {
      net = n.bRunning ? net + 1 : Math.max(0, net - 1);
      const running = net > 0;
      if (running !== lastPushed) {
        void setGameRunning(running)
          .then(() => { lastPushed = running; })
          .catch(() => {});
      }
    });
  } catch {
    return undefined;
  }
  if (!sub) return undefined;
  return () => sub.unregister();
}
