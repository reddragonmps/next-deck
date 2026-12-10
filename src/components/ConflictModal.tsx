import type { CSSProperties } from "react";
import { useEffect, useRef, useState } from "react";
import { DialogButton } from "@decky/ui";
import { addEventListener, removeEventListener } from "@decky/api";
import { getConflicts, resolveConflicts } from "../backend";
import { t } from "../i18n";
import { errMsg } from "../lib/ui";
import type { ConflictInfo } from "../types";
import { ArmadaDialogBody, ArmadaDialogFooter, ArmadaDialogHeader, ArmadaModalRoot } from "../armada-control/components/ArmadaModalRoot";
import { LoadingState } from "../armada-control/components/LoadingState";
import { SteamNavigation } from "../armada-control/components/SteamNavigation";
import { theme } from "../armada-control/theme";

const introStyle: CSSProperties = {
  opacity: 0.85, paddingBottom: theme.spaceMedium, overflowWrap: "anywhere",
};

const itemStyle: CSSProperties = {
  paddingBottom: theme.spaceMedium,
};

const pathStyle: CSSProperties = {
  fontSize: theme.textSmall, overflowWrap: "anywhere",
};

const buttonsStyle: CSSProperties = {
  display: "flex", gap: theme.spaceMedium, paddingTop: theme.spaceSmall,
};

const emptyStyle: CSSProperties = { opacity: 0.85, textAlign: "center" };

const conflictKey = (c: ConflictInfo) => JSON.stringify([c.pair, c.rel, c.path]);

function ConflictRow({ conflict, onResolve }: {
  conflict: ConflictInfo;
  onResolve: (conflict: ConflictInfo, keep: "local" | "cloud") => void;
}) {
  const row = useRef<HTMLDivElement>(null);

  const swapKeepFocus = () => {
    const el = row.current;
    if (!el) return false;
    const buttons = el.querySelectorAll("button");
    if (buttons.length < 2) return false;
    const active = el.ownerDocument.activeElement;
    const target = active === buttons[0] ? buttons[1]
      : active === buttons[1] ? buttons[0]
      : null;
    if (!target) return false;
    target.focus();
    return true;
  };

  return (
    <div style={itemStyle}>
      <div style={pathStyle}>
        {conflict.rel
          ? `${conflict.pair}/${conflict.rel}: ${conflict.path}`
          : `${conflict.pair}: ${conflict.path}`}
      </div>
      <SteamNavigation
        tabIndex={-1}
        noFocusRing
        onMoveLeft={() => swapKeepFocus()}
        onMoveRight={() => swapKeepFocus()}
      >
        <div style={buttonsStyle} ref={row}>
          <DialogButton onClick={() => onResolve(conflict, "local")}>
            {t("conflicts.keepLocal")}
          </DialogButton>
          <DialogButton onClick={() => onResolve(conflict, "cloud")}>
            {t("conflicts.keepCloud")}
          </DialogButton>
        </div>
      </SteamNavigation>
    </div>
  );
}

export function ConflictModal({ closeModal }: { closeModal?: () => void }) {
  const [conflicts, setConflicts] = useState<ConflictInfo[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    const pull = () => {
      getConflicts()
        .then((result) => {
          if (!alive) return;
          setError("");
          setConflicts(result.conflicts);
        })
        .catch((err) => { if (alive) setError(errMsg(err)); });
    };
    pull();
    const listener = addEventListener<[]>("nextdeck/conflicts", pull);
    return () => {
      alive = false;
      removeEventListener("nextdeck/conflicts", listener);
    };
  }, []);

  const resolve = (conflict: ConflictInfo, keep: "local" | "cloud") => {
    resolveConflicts([{ ...conflict, keep }])
      .then((result) => {
        if (result.failed.length > 0) {
          setError(result.failed
            .map((f) => `${f.path}: ${f.error}`)
            .join("; "));
          return;
        }
        setConflicts((prev) => prev
          ? prev.filter((c) => conflictKey(c) !== conflictKey(conflict))
          : prev);
      })
      .catch((err) => setError(errMsg(err)));
  };

  return (
    <ArmadaModalRoot closeModal={closeModal} onCancel={closeModal}>
      <ArmadaDialogHeader>{t("conflicts.title")}</ArmadaDialogHeader>
      <ArmadaDialogBody>
        <div style={introStyle}>{t("conflicts.intro")}</div>
        {error !== "" && (
          <div className="armada-note-error" style={itemStyle}>{error}</div>
        )}
        {conflicts === null ? (
          <LoadingState compact />
        ) : conflicts.length === 0 ? (
          <div style={emptyStyle}>{t("conflicts.empty")}</div>
        ) : (
          conflicts.map((conflict) => (
            <ConflictRow key={conflictKey(conflict)}
                         conflict={conflict} onResolve={resolve} />
          ))
        )}
      </ArmadaDialogBody>
      <ArmadaDialogFooter>
        <DialogButton onClick={closeModal}>{t("common.close")}</DialogButton>
      </ArmadaDialogFooter>
    </ArmadaModalRoot>
  );
}