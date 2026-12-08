import type { CSSProperties } from "react";
import { useEffect, useState } from "react";
import { DialogButton, DialogButtonPrimary, Field } from "@decky/ui";
import { browseRemote } from "../backend";
import { t } from "../i18n";
import { errMsg } from "../lib/ui";
import { uiIcons } from "../icons";
import { ArmadaDialogBody, ArmadaDialogFooter, ArmadaDialogHeader, ArmadaModalRoot } from "../armada-control/components/ArmadaModalRoot";
import { LoadingState } from "../armada-control/components/LoadingState";
import { theme } from "../armada-control/theme";
import { ButtonRow } from "../armada-control/components/widgets";

const pickerPathStyle: CSSProperties = {
  opacity: 0.85, overflowWrap: "anywhere", paddingBottom: theme.spaceMedium,
};

const pickerStatusStyle: CSSProperties = {
  textAlign: "center", paddingBlock: theme.spaceLarge,
};

const pickerEmptyStyle: CSSProperties = { ...pickerStatusStyle, opacity: 0.85 };

export function FolderPickerModal({ initialPath = "/", onPick, closeModal }: {
  initialPath?: string;
  onPick: (path: string) => void;
  closeModal?: () => void;
}) {
  const [path, setPath] = useState(initialPath);
  const [entries, setEntries] = useState<string[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    setEntries(null);
    setError("");
    browseRemote(path)
      .then((result) => {
        if (!alive) return;
        setPath(result.path);
        setEntries(result.entries);
      })
      .catch((err) => { if (alive) setError(errMsg(err)); });
    return () => { alive = false; };
  }, [path, attempt]);

  const segments = path.split("/").filter(Boolean);
  const parent = segments.length > 0
    ? "/" + segments.slice(0, -1).join("/")
    : null;
  const enter = (name: string) =>
    setPath(path === "/" ? "/" + name : path + "/" + name);
  const choose = () => { onPick(path); closeModal?.(); };

  return (
    <ArmadaModalRoot closeModal={closeModal} onCancel={closeModal}>
      <ArmadaDialogHeader>{t("folders.pickerTitle")}</ArmadaDialogHeader>
      <ArmadaDialogBody>
        <div style={pickerPathStyle}>{path}</div>
        {parent !== null && (
          <Field
            icon={uiIcons.ArrowUp}
            label={t("folders.up")}
            description={parent}
            focusable
            highlightOnFocus
            onClick={() => setPath(parent)}
            onActivate={() => setPath(parent)}
          />
        )}
        {error !== "" ? (
          <>
            <div className="armada-note-error" style={pickerStatusStyle}>{error}</div>
            <ButtonRow onClick={() => setAttempt(attempt + 1)}>
              {t("common.retry")}
            </ButtonRow>
          </>
        ) : entries === null ? (
          <LoadingState compact />
        ) : entries.length === 0 ? (
          <div style={pickerEmptyStyle}>{t("folders.empty")}</div>
        ) : (
          entries.map((name) => (
            <Field
              key={name}
              icon={uiIcons.Folder}
              label={name}
              focusable
              highlightOnFocus
              onClick={() => enter(name)}
              onActivate={() => enter(name)}
            />
          ))
        )}
      </ArmadaDialogBody>
      <ArmadaDialogFooter>
        <DialogButtonPrimary onClick={choose}>{t("folders.selectHere")}</DialogButtonPrimary>
        <DialogButton onClick={closeModal}>{t("common.cancel")}</DialogButton>
      </ArmadaDialogFooter>
    </ArmadaModalRoot>
  );
}
