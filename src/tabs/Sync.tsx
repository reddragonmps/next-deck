import type { CSSProperties } from "react";
import { PanelSection } from "@decky/ui";
import { syncNow } from "../backend";
import { t } from "../i18n";
import { formatLastSync, errMsg, toastError } from "../lib/ui";
import type { Status } from "../types";
import { ConflictModal } from "../components/ConflictModal";
import { LogsModal } from "../components/LogsModal";
import { showArmadaModal } from "../armada-control/components/modalFocusView";
import { theme } from "../armada-control/theme";
import { ButtonRow, SupportingText } from "../armada-control/components/widgets";

const warningStyle: CSSProperties = { color: theme.warning };

export function SyncTab({ status }: { status: Status }) {
  const syncing = status.state === "syncing";

  const onSyncNow = async () => {
    try { await syncNow(); } catch (error) { toastError(errMsg(error)); }
  };

  return (
    <PanelSection>
      <ButtonRow variant="primary" layout="below" disabled={syncing} onClick={onSyncNow}>
        {t("sync.now")}
      </ButtonRow>
      <ButtonRow layout="below" bottomSeparator="none" onClick={() => showArmadaModal(<LogsModal />)}>
        {t("sync.logs")}
      </ButtonRow>
      <div className="armada-section-divider" />
      <SupportingText>{t("sync.lastSync", { value: formatLastSync(status.last_sync_at) })}</SupportingText>
      {syncing && (
        <SupportingText>
          {t("sync.syncing", {
            pair: status.current_pair ? `: ${status.current_pair}` : "",
            queued: status.queued > 0 ? t("sync.queued", { count: status.queued }) : "",
          })}
        </SupportingText>
      )}
      {status.state === "error" && (
        <SupportingText className="armada-note-error">
          {t("sync.failed", { pair: status.current_pair ? ` (${status.current_pair})` : "" })}
        </SupportingText>
      )}
      {status.watcher === "unavailable" && (
        <SupportingText><span style={warningStyle}>{t("sync.watcherUnavailable")}</span></SupportingText>
      )}
      {status.gaming && (
        <SupportingText><span style={warningStyle}>{t("sync.gamePaused")}</span></SupportingText>
      )}
      {status.conflicts.length > 0 && (
        <>
          <div className="armada-section-divider" />
          <SupportingText><span style={warningStyle}>{t("sync.conflicts", { count: status.conflicts.length })}</span></SupportingText>
          <ButtonRow layout="below" onClick={() => showArmadaModal(<ConflictModal />)}>
            {t("sync.resolveConflicts")}
          </ButtonRow>
        </>
      )}
    </PanelSection>
  );
}