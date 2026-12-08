import type { CSSProperties } from "react";
import { useEffect, useRef, useState } from "react";
import { DialogButton } from "@decky/ui";
import { addEventListener, removeEventListener } from "@decky/api";
import { getLogs, setLogStream } from "../backend";
import { t } from "../i18n";
import { ArmadaDialogBody, ArmadaDialogFooter, ArmadaDialogHeader, ArmadaModalRoot } from "../armada-control/components/ArmadaModalRoot";
import { theme } from "../armada-control/theme";

const logsStyle: CSSProperties = {
  margin: 0,
  fontSize: theme.textSmall,
  fontFamily: "monospace",
  whiteSpace: "pre-wrap",
  wordBreak: "break-all",
};

export function LogsModal({ closeModal }: { closeModal?: () => void }) {
  const [lines, setLines] = useState<string[]>([]);
  const endRef = useRef(0);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    const pull = (since: number) => {
      getLogs(since)
        .then((result) => {
          if (!alive) return;
          endRef.current = result.end;
          setLines((prev) => [...prev, ...result.lines].slice(-1000));
        })
        .catch(() => {});
    };
    setLogStream(true);
    pull(0);
    const listener = addEventListener<[]>("nextdeck/logs_updated", () => {
      pull(endRef.current);
    });
    return () => {
      alive = false;
      removeEventListener("nextdeck/logs_updated", listener);
      setLogStream(false);
    };
  }, []);

  useEffect(() => bottom.current?.scrollIntoView({ block: "end" }), [lines]);

  return (
    <ArmadaModalRoot closeModal={closeModal} onCancel={closeModal}>
      <ArmadaDialogHeader>{t("logs.title")}</ArmadaDialogHeader>
      <ArmadaDialogBody>
        <pre style={logsStyle}>
          {lines.length ? lines.join("\n") : t("logs.empty")}
        </pre>
        <div ref={bottom} />
      </ArmadaDialogBody>
      <ArmadaDialogFooter>
        <DialogButton onClick={closeModal}>{t("common.close")}</DialogButton>
      </ArmadaDialogFooter>
    </ArmadaModalRoot>
  );
}
