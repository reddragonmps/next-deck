import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { PanelSection } from "@decky/ui";
import { addEventListener, removeEventListener } from "@decky/api";
import { getState } from "./backend";
import { t } from "./i18n";
import { errMsg, toastSynced } from "./lib/ui";
import type { StatePayload, Status, SyncedPayload } from "./types";
import { ArmadaStyles } from "./armada-control/components/ArmadaStyles";
import { TabNavigation } from "./armada-control/components/TabNavigation";
import { tabIcons } from "./icons";
import { LoadingState } from "./armada-control/components/LoadingState";
import { ButtonRow, SupportingText } from "./armada-control/components/widgets";
import { startGameTracking } from "./lib/gameSessions";
import { ConfigTab, ServerTab, ConfigDrafts, draftsFromConfig } from "./tabs/Config";
import { FoldersTab } from "./tabs/Folders";
import { SyncTab } from "./tabs/Sync";

export function Content() {
  const [tab, setTab] = useState("Sync");
  const [state, setState] = useState<StatePayload | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<ConfigDrafts | null>(null);
  const draftsInitialized = useRef(false);
  const mounted = useRef(true);
  const loadRequest = useRef(0);

  const load = useCallback(async () => {
    if (!mounted.current) return;
    const request = ++loadRequest.current;
    setLoadError(null);
    try {
      const next = await getState();
      if (mounted.current && request === loadRequest.current) setState(next);
    } catch (error) {
      if (mounted.current && request === loadRequest.current) setLoadError(errMsg(error));
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    void load();
    const statusListener = addEventListener<[status: Status]>("nextdeck/status", (status) => {
      setState((prev) => (prev ? { ...prev, status } : prev));
    });
    const syncedListener = addEventListener<[info: SyncedPayload]>("nextdeck/synced", (info) => {
      toastSynced(info);
    });
    const stopGameTracking = startGameTracking();
    return () => {
      mounted.current = false;
      loadRequest.current++;
      removeEventListener("nextdeck/status", statusListener);
      removeEventListener("nextdeck/synced", syncedListener);
      if (stopGameTracking) stopGameTracking();
    };
  }, [load]);

  useEffect(() => {
    if (!state || draftsInitialized.current) return;
    draftsInitialized.current = true;
    setDrafts(draftsFromConfig(state.config));
  }, [state]);

  const setDraft = (patch: Partial<ConfigDrafts>) =>
    setDrafts((prev) => (prev ? { ...prev, ...patch } : prev));

  const startup = loadError !== null ? (
    <PanelSection>
      <div role="alert">
        <SupportingText className="armada-note-error">{t("common.loadError")}: {loadError}</SupportingText>
      </div>
      <ButtonRow layout="below" onClick={() => { void load(); }}>{t("common.retry")}</ButtonRow>
    </PanelSection>
  ) : <LoadingState label={t("common.loadingSettings")} />;

  const panels: Record<string, ReactNode> = state ? {
    Sync: <SyncTab status={state.status} />,
    Folders: <FoldersTab config={state.config} homeDir={state.home_dir} onChanged={() => { void load(); }} />,
    Server: drafts
      ? <ServerTab drafts={drafts} setDrafts={setDraft} config={state.config} onSaved={() => { void load(); }} />
      : <LoadingState compact />,
    Config: drafts
      ? <ConfigTab drafts={drafts} setDrafts={setDraft} config={state.config} onSaved={() => { void load(); }} />
      : <LoadingState compact />,
  } : {};

  return <>
    <ArmadaStyles />
    <TabNavigation
      activeTab={tab}
      onShowTab={setTab}
      tabs={[
        { id: "Sync", title: t("tab.sync"), icon: tabIcons.Sync, content: state ? panels.Sync : startup },
        { id: "Folders", title: t("tab.folders"), icon: tabIcons.Folders, content: state ? panels.Folders : startup },
        { id: "Server", title: t("tab.server"), icon: tabIcons.Server, content: state ? panels.Server : startup },
        { id: "Config", title: t("tab.config"), icon: tabIcons.Config, content: state ? panels.Config : startup },
      ]}
    />
  </>;
}
