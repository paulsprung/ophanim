import { api } from "./api";
import { useApp } from "./app";
import { t } from "./i18n";
import { ask, toast, toastError } from "./ui";

/**
 * Scharf und unscharf, gleich im Livebild und in der Übersicht.
 * `effective` ist der Zustand der Anlage laut /overview, me.armed derselbe laut /auth/me: von Hand scharf oder laut
 * Zeitplan. Wer mitten in einem Zeitplan-Fenster unscharf schaltet, bleibt es bis zu dessen Ende.
 */
export function useArming(effective: boolean | undefined, onChange?: () => void) {
  const { me, canAny, reloadMe } = useApp();
  const armed = effective ?? me.armed;
  const bySchedule = armed && !!me.armed_by_schedule;
  const toggle = async () => {
    const arm = !armed;
    const ok = await ask(
      arm ? t("Arm the system?") : t("Disarm the system?"),
      arm ? t("Alarm rules marked “Only when armed” send alarms again.")
        : bySchedule ? t("The schedule armed the system. Disarming lasts until the current schedule period ends. Alarm rules marked “Only when armed” stop sending alarms until then.")
          : t("Alarm rules marked “Only when armed” stop sending alarms. Camera outages and manual alarms still do."),
      arm ? t("Arm") : t("Disarm"), "primary",
    );
    if (!ok) return;
    try {
      await api("/arm", "POST", { armed: arm });
      await reloadMe();
      onChange?.();
      toast(arm ? t("System armed.") : t("System disarmed."));
    } catch (e) { toastError(e); }
  };
  return { armed, bySchedule, can: canAny("arm"), toggle, label: bySchedule ? t("System armed by schedule") : armed ? t("System armed") : t("System disarmed") };
}
