import { callable } from "@decky/api";
import type {
  BrowsePayload,
  ConfigPayload,
  ConflictListPayload,
  LogsPayload,
  Pair,
  ResolveDecision,
  ResolvePayload,
  StatePayload,
} from "./types";

export const getState = callable<[], StatePayload>("get_state");
export const saveConfig = callable<[ConfigPayload], void>("save_config");
export const addPair = callable<[string], Pair>("add_pair");
export const updatePair = callable<[number, Partial<Pair>], void>("update_pair");
export const removePair = callable<[number], void>("remove_pair");
export const syncNow = callable<[], void>("sync_now");
export const setGameRunning = callable<[boolean], void>("set_game_running");
export const getLogs = callable<[number], LogsPayload>("get_logs");
export const setLogStream = callable<[boolean], void>("set_log_stream");
export const browseRemote = callable<[string], BrowsePayload>("browse_remote");
export const getConflicts = callable<[], ConflictListPayload>("get_conflicts");
export const resolveConflicts =
  callable<[ResolveDecision[]], ResolvePayload>("resolve_conflicts");
