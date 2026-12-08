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
  pause_sync_on_game: boolean;
  pairs: Pair[];
}

export interface ConfigPayload {
  user: string;
  password: string;
  url: string;
  sync_interval_value: number;
  sync_interval_unit: IntervalUnit;
  watch_changes: boolean;
  follow_symlinks: boolean;
  sync_on_boot: boolean;
  pause_sync_on_game: boolean;
  pairs: Pair[];
}

export type SyncState = "idle" | "syncing" | "error";

export interface Status {
  state: SyncState;
  last_sync_at: string | null;
  current_pair: string | null;
  queued: number;
  watcher: "on" | "off" | "unavailable";
  gaming: boolean;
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
  rel: string | null;
  ok: boolean;
}
