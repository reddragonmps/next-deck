import { Fragment, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { PanelSection, TextField } from "@decky/ui";
import { FileSelectionType, openFilePicker } from "@decky/api";
import { addPair, removePair, updatePair } from "../backend";
import { t } from "../i18n";
import { errMsg, toastError } from "../lib/ui";
import type { Config, Pair } from "../types";
import { uiIcons } from "../icons";
import { ArmadaConfirmModal } from "../armada-control/components/ArmadaModalRoot";
import { FolderPickerModal } from "../components/FolderPickerModal";
import { showArmadaModal } from "../armada-control/components/modalFocusView";
import { theme } from "../armada-control/theme";
import { ControlRow, CompactButton, SupportingText } from "../armada-control/components/widgets";
import { SteamNavigation } from "../armada-control/components/SteamNavigation";

const iconButtonStyle: CSSProperties = {
  width: "2rem", height: "2rem", minWidth: 0, minHeight: 0, padding: 0,
  display: "flex", alignItems: "center", justifyContent: "center",
  flex: "none",
};

const rowStyle: CSSProperties = {
  display: "flex", justifyContent: "space-between", alignItems: "center",
  gap: theme.spaceMedium, width: "100%",
};

const rowTitleStyle: CSSProperties = {
  flex: "0 1 auto", minWidth: 0,
  overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
};

const pairPathStyle: CSSProperties = {
  flex: 1, minWidth: 0, opacity: 0.85,
  overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap",
};

const addRowStyle: CSSProperties = {
  display: "flex", gap: theme.spaceMedium, alignItems: "center", width: "100%",
};

const addFieldStyle: CSSProperties = { flex: 1, minWidth: 0 };

const addButtonStyle: CSSProperties = { display: "flex", flex: "none" };

function displayLocal(path: string, homeDir: string): string {
  if (!path || !homeDir) return path;
  const home = homeDir.replace(/\/+$/, "");
  const name = home.split("/").filter(Boolean).pop() ?? "";
  const prefixes = new Set([home]);
  if (name) { prefixes.add("/home/" + name); prefixes.add("/var/home/" + name); }
  for (const prefix of prefixes) {
    if (path === prefix) return "~";
    if (path.startsWith(prefix + "/")) return "~" + path.slice(prefix.length);
  }
  return path;
}

function PairRow({ idx, pair, homeDir, onChanged }: { idx: number; pair: Pair; homeDir: string; onChanged: () => void }) {
  const pickLocal = async () => {
    try {
      const result = await openFilePicker(
        FileSelectionType.FOLDER, pair.local || homeDir || "/", false, true);
      await updatePair(idx, { local: result.path });
      onChanged();
    } catch (error) {
      if (errMsg(error) !== "User canceled") toastError(errMsg(error));
    }
  };

  const remove = async () => {
    try { await removePair(idx); onChanged(); } catch (error) { toastError(errMsg(error)); }
  };

  const confirmRemove = () => {
    showArmadaModal(
      <ArmadaConfirmModal
        title={t("folders.confirmRemoveTitle")}
        description={t("folders.confirmRemoveBody", { name: pair.name })}
        confirmText={t("folders.remove")}
        cancelText={t("common.cancel")}
        onConfirm={remove}
      />,
    );
  };

  const browseCloud = () => {
    showArmadaModal(
      <FolderPickerModal
        initialPath={pair.remote_path || "/"}
        onPick={async (picked) => {
          if (picked !== pair.remote_path) {
            try { await updatePair(idx, { remote_path: picked }); }
            catch (error) { toastError(errMsg(error)); }
          }
          onChanged();
        }}
      />,
    );
  };

  return (
    <>
      <ControlRow>
        <div style={rowStyle}>
          <strong style={rowTitleStyle}>{pair.name}</strong>
          <CompactButton
            onClick={confirmRemove}
            aria-label={t("folders.remove")}
            onOKActionDescription={t("folders.remove")}
            style={iconButtonStyle}
          >{uiIcons.Trash}</CompactButton>
        </div>
      </ControlRow>
      <ControlRow>
        <div style={rowStyle}>
          <div style={pairPathStyle}>{displayLocal(pair.local, homeDir)}</div>
          <CompactButton
            onClick={pickLocal}
            aria-label={t("folders.pickFolder")}
            onOKActionDescription={t("folders.pickFolder")}
            style={iconButtonStyle}
          >{uiIcons.FolderOpen}</CompactButton>
        </div>
      </ControlRow>
      <ControlRow>
        <div style={rowStyle}>
          <div style={pairPathStyle}>{pair.remote_path}</div>
          <CompactButton
            onClick={browseCloud}
            aria-label={t("folders.browseCloud")}
            onOKActionDescription={t("folders.browseCloud")}
            style={iconButtonStyle}
          >{uiIcons.Cloud}</CompactButton>
        </div>
      </ControlRow>
    </>
  );
}

export function FoldersTab({ config, homeDir, onChanged }: { config: Config; homeDir: string; onChanged: () => void }) {
  const [newName, setNewName] = useState("");
  const addRow = useRef<HTMLDivElement>(null);

  const swapAddFocus = () => {
    const row = addRow.current;
    if (!row) return false;
    const input = row.querySelector<HTMLInputElement>("input");
    const button = row.querySelector<HTMLButtonElement>("button");
    if (!input || !button) return false;
    const active = row.ownerDocument.activeElement;
    const target = active === input ? button : active === button ? input : null;
    if (!target) return false;
    target.focus();
    return true;
  };

  const onAdd = async () => {
    const name = newName.trim();
    if (!name) return;
    try {
      await addPair(name);
      setNewName("");
      onChanged();
    } catch (error) { toastError(errMsg(error)); }
  };

  return (
    <PanelSection>
      {config.pairs.length === 0 && (
        <SupportingText>{t("folders.emptyList")}</SupportingText>
      )}
      {config.pairs.map((pair, index) => (
        <Fragment key={pair.name}>
          {index > 0 && <div className="armada-section-divider" />}
          <PairRow idx={index} pair={pair} homeDir={homeDir} onChanged={onChanged} />
        </Fragment>
      ))}
      {config.pairs.length > 0 && <div className="armada-section-divider" />}
      <ControlRow>
        <SteamNavigation
          style={{ width: "100%" }}
          tabIndex={-1}
          noFocusRing
          onMoveLeft={() => swapAddFocus()}
          onMoveRight={() => swapAddFocus()}
        >
          <div style={addRowStyle} ref={addRow}>
            <div style={addFieldStyle}>
              <TextField
                value={newName}
                onChange={(event) => setNewName(event.target.value)}
                placeholder={t("folders.newName")}
                aria-label={t("folders.newName")}
                style={{ whiteSpace: "nowrap" }}
              />
            </div>
            <span style={addButtonStyle}>
              <CompactButton
                onClick={onAdd}
                aria-label={t("folders.add")}
                onOKActionDescription={t("folders.add")}
                style={iconButtonStyle}
              >{uiIcons.Plus}</CompactButton>
            </span>
          </div>
        </SteamNavigation>
      </ControlRow>
    </PanelSection>
  );
}