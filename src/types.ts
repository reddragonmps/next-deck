export interface Pair {
  name: string;
  local: string;
  remote_path: string;
}

export type IntervalUnit = "s" | "m" | "h";

export interface Config {
  user: string;
  password_set: boolean;
  url: string;
  sync_interval_value: number;
  sync_interval_unit: IntervalUnit;
  watch_changes: boolean;
  follow_symlinks: boolean;
  sync_on_boot: boolean;
  sync_on_wake: boolean;
  pause_sync_on_game: boolean;
  pairs: Pair[];
}

export type ConfigPayload = Omit<Config, "password_set"> & { password: string };

export type SyncState = "idle" | "syncing" | "error";

export interface ConflictInfo {
  pair: string;
  rel: string | null;
  path: string;
}

export interface Status {
  state: SyncState;
  last_sync_at: string | null;
  current_pair: string | null;
  queued: number;
  watcher: "on" | "off" | "unavailable";
  gaming: boolean;
  conflicts: ConflictInfo[];
}

export interface StatePayload {
  config: Config;
  status: Status;
  home_dir: string;
}

export interface LogsPayload {
  end: number;
  lines: string[];
}

export interface BrowsePayload {
  path: string;
  entries: string[];
}

export interface SyncedPayload {
  pair: string;
  ok: boolean;
}

export interface ConflictCountPayload {
  count: number;
}

export interface ConflictListPayload {
  conflicts: ConflictInfo[];
}

export interface ResolveDecision {
  pair: string;
  rel: string | null;
  path: string;
  keep: "local" | "cloud";
}

export interface ResolvePayload {
  resolved: ConflictInfo[];
  failed: (ConflictInfo & { error: string })[];
}
