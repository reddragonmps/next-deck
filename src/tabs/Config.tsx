import type { CSSProperties } from "react";
import { Dropdown, Field, PanelSection, TextField } from "@decky/ui";
import { toaster } from "@decky/api";
import { saveConfig } from "../backend";
import { t } from "../i18n";
import { errMsg, toastError } from "../lib/ui";
import type { Config, IntervalUnit } from "../types";
import { theme } from "../armada-control/theme";
import { ButtonRow, ControlRow, ToggleRow } from "../armada-control/components/widgets";

const intervalRowStyle: CSSProperties = {
  display: "flex", alignItems: "center", gap: theme.spaceMedium,
};

const intervalValueStyle: CSSProperties = { flex: "none", width: "3rem" };

const intervalUnitStyle: CSSProperties = { flex: 1, minWidth: 0 };

export interface ConfigDrafts {
  user: string;
  password: string;
  url: string;
  intervalValue: string;
  unit: IntervalUnit;
  syncOnBoot: boolean;
  watchChanges: boolean;
  followSymlinks: boolean;
  pauseOnGame: boolean;
}

export function draftsFromConfig(config: Config): ConfigDrafts {
  return {
    user: config.user,
    password: "",
    url: config.url,
    intervalValue: String(config.sync_interval_value),
    unit: config.sync_interval_unit,
    syncOnBoot: config.sync_on_boot,
    watchChanges: config.watch_changes,
    followSymlinks: config.follow_symlinks,
    pauseOnGame: config.pause_sync_on_game,
  };
}

const UNITS: IntervalUnit[] = ["s", "m", "h"];

interface SettingsTabProps {
  drafts: ConfigDrafts;
  setDrafts: (patch: Partial<ConfigDrafts>) => void;
  config: Config;
  onSaved: () => void;
}

function saveSettings(drafts: ConfigDrafts, config: Config, onSaved: () => void) {
  return async () => {
    const value = Number.parseInt(drafts.intervalValue, 10);
    if (!Number.isInteger(value) || value < 1) {
      toastError(t("config.intervalInvalid"));
      return;
    }
    try {
      await saveConfig({
        user: drafts.user.trim(),
        password: drafts.password,
        url: drafts.url.trim(),
        sync_interval_value: value,
        sync_interval_unit: drafts.unit,
        watch_changes: drafts.watchChanges,
        follow_symlinks: drafts.followSymlinks,
        sync_on_boot: drafts.syncOnBoot,
        pause_sync_on_game: drafts.pauseOnGame,
        pairs: config.pairs,
      });
      toaster.toast({ title: "Next Deck", body: t("config.saved") });
      onSaved();
    } catch (error) { toastError(errMsg(error)); }
  };
}

export function ServerTab({ drafts, setDrafts, config, onSaved }: SettingsTabProps) {
  const onSave = saveSettings(drafts, config, onSaved);
  return (
    <PanelSection>
      <ControlRow>
        <Field bottomSeparator="standard" childrenLayout="below">
          <TextField
            placeholder={t("config.user")}
            aria-label={t("config.user")}
            value={drafts.user}
            onChange={(event) => setDrafts({ user: event.target.value })}
          />
        </Field>
      </ControlRow>
      <ControlRow>
        <Field bottomSeparator="standard" childrenLayout="below">
          <TextField
            bIsPassword
            placeholder={t("config.password")}
            aria-label={t("config.password")}
            value={drafts.password}
            onChange={(event) => setDrafts({ password: event.target.value })}
          />
        </Field>
      </ControlRow>
      <ControlRow>
        <Field bottomSeparator="standard" childrenLayout="below">
          <TextField
            placeholder={t("config.url")}
            aria-label={t("config.url")}
            value={drafts.url}
            onChange={(event) => setDrafts({ url: event.target.value })}
          />
        </Field>
      </ControlRow>
      <ButtonRow variant="primary" layout="below" bottomSeparator="none" onClick={onSave}>
        {t("config.save")}
      </ButtonRow>
    </PanelSection>
  );
}

export function ConfigTab({ drafts, setDrafts, config, onSaved }: SettingsTabProps) {
  const onSave = saveSettings(drafts, config, onSaved);
  return (
    <PanelSection>
      <ControlRow>
        <Field label={t("config.syncEvery")} childrenLayout="inline"
               childrenContainerWidth="max" bottomSeparator="standard">
          <div style={intervalRowStyle}>
            <TextField
              style={intervalValueStyle}
              mustBeNumeric
              aria-label={t("config.syncEvery")}
              value={drafts.intervalValue}
              onChange={(event) => setDrafts({ intervalValue: event.target.value })}
            />
            <div style={intervalUnitStyle}>
              <Dropdown
                rgOptions={UNITS.map((unit) => ({ data: unit, label: unit }))}
                selectedOption={drafts.unit}
                onChange={(option) => setDrafts({ unit: option.data })}
              />
            </div>
          </div>
        </Field>
      </ControlRow>
      <ToggleRow
        label={t("config.syncOnBoot")}
        value={drafts.syncOnBoot}
        onChange={(syncOnBoot) => setDrafts({ syncOnBoot })}
      />
      <ToggleRow
        label={t("config.watchChanges")}
        value={drafts.watchChanges}
        onChange={(watchChanges) => setDrafts({ watchChanges })}
      />
      <ToggleRow
        label={t("config.followSymlinks")}
        value={drafts.followSymlinks}
        onChange={(followSymlinks) => setDrafts({ followSymlinks })}
      />
      <ToggleRow
        label={t("config.pauseOnGame")}
        value={drafts.pauseOnGame}
        onChange={(pauseOnGame) => setDrafts({ pauseOnGame })}
      />
      <ButtonRow variant="primary" layout="below" bottomSeparator="none" onClick={onSave}>
        {t("config.save")}
      </ButtonRow>
    </PanelSection>
  );
}