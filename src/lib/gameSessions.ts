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
  const counts = new Map<string, number>();
  let lastPushed: boolean | undefined;
  let sub: Unregisterable | undefined;
  try {
    sub = sessions.RegisterForAppLifetimeNotifications((n: LifetimeNotification) => {
      const key = `${n.unAppID}:${n.nInstanceID}`;
      const count = counts.get(key) ?? 0;
      const next = n.bRunning ? count + 1 : Math.max(0, count - 1);
      if (next > 0) counts.set(key, next);
      else counts.delete(key);
      const running = counts.size > 0;
      if (running !== lastPushed) {
        lastPushed = running;
        void setGameRunning(running).catch(() => {});
      }
    });
  } catch {
    return undefined;
  }
  if (!sub) return undefined;
  return () => sub.unregister();
}
