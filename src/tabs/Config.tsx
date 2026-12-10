import type { CSSProperties } from "react";
import { Dropdown, Field, PanelSection, TextField } from "@decky/ui";
import { saveConfig } from "../backend";
import { t } from "../i18n";
import { errMsg, toast, toastError } from "../lib/ui";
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
  syncOnWake: boolean;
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
    syncOnWake: config.sync_on_wake,
    watchChanges: config.watch_changes,
    followSymlinks: config.follow_symlinks,
    pauseOnGame: config.pause_sync_on_game,
  };
}

const UNITS: IntervalUnit[] = ["s", "m", "h"];

function ServerField({ label, value, onChange, isPassword = false }: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  isPassword?: boolean;
}) {
  return (
    <ControlRow>
      <Field bottomSeparator="standard" childrenLayout="below">
        <TextField
          placeholder={label}
          aria-label={label}
          bIsPassword={isPassword}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      </Field>
    </ControlRow>
  );
}

interface SettingsTabProps {
  drafts: ConfigDrafts;
  setDrafts: (patch: Partial<ConfigDrafts>) => void;
  config: Config;
  onSaved: () => void;
}

function saveSettings(drafts: ConfigDrafts, config: Config, onSaved: () => void) {
  return async () => {
    const value = Number.parseInt(drafts.intervalValue, 10);
    if (!Number.isInteger(value) || value < 0) {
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
        sync_on_wake: drafts.syncOnWake,
        pause_sync_on_game: drafts.pauseOnGame,
        pairs: config.pairs,
      });
      toast(t("config.saved"));
      onSaved();
    } catch (error) { toastError(errMsg(error)); }
  };
}

export function ServerTab({ drafts, setDrafts, config, onSaved }: SettingsTabProps) {
  const onSave = saveSettings(drafts, config, onSaved);
  return (
    <PanelSection>
      <ServerField label={t("config.user")} value={drafts.user}
                   onChange={(user) => setDrafts({ user })} />
      <ServerField label={t("config.password")} value={drafts.password} isPassword
                   onChange={(password) => setDrafts({ password })} />
      <ServerField label={t("config.url")} value={drafts.url}
                   onChange={(url) => setDrafts({ url })} />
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
        label={t("config.syncOnWake")}
        value={drafts.syncOnWake}
        onChange={(syncOnWake) => setDrafts({ syncOnWake })}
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