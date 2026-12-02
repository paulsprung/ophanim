import { useEffect, useState, type CSSProperties, type ImgHTMLAttributes, type ReactNode } from "react";
import { apiPath, DEMO, type Ev } from "./api";
import { t } from "./i18n";
import { toast } from "./ui";

/** Bild von der API. In der Demo wird es im Browser gezeichnet. */
export function Img({ path, onError, ...rest }: { path: string } & Omit<ImgHTMLAttributes<HTMLImageElement>, "src">) {
  const [src, setSrc] = useState(DEMO ? "" : `/api${path}`);
  const [broken, setBroken] = useState(false);
  useEffect(() => {
    setBroken(false);
    if (import.meta.env.VITE_DEMO === "1") {
      let off = false;
      import("./demo/api").then((m) => m.demoImage(path)).then((u) => !off && setSrc(u));
      return () => { off = true; };
    }
    setSrc(`/api${path}`);
  }, [path]);
  // Ein Bild, das nicht kommt, verschwindet, statt als kaputtes Symbol stehen zu bleiben.
  return src && !broken ? <img src={src} onError={(e) => { setBroken(true); onError?.(e); }} {...rest} /> : null;
}

/** Vorschau eines Ereignisses, auf das erkannte Objekt zugeschnitten. */
export function Crop({ e }: { e: Ev }) {
  if (!e.has_snapshot) return null;
  let style: CSSProperties = { inset: 0, width: "100%", height: "100%", objectFit: "cover" };
  if (e.box) {
    const [x1, y1, x2, y2] = e.box, bw = Math.max(0.05, x2 - x1), bh = Math.max(0.05, y2 - y1);
    // Ausschnitt im Verhältnis 4:3 um den Kasten, mindestens ein Viertel des Bildes breit.
    const w = Math.min(1, Math.max(0.26, bw * 1.5, bh * 1.35 * (9 / 16) * (4 / 3))), h = Math.min(1, w * (16 / 9) * (3 / 4));
    const x = Math.min(1 - w, Math.max(0, (x1 + x2) / 2 - w / 2)), y = Math.min(1 - h, Math.max(0, (y1 + y2) / 2 - h / 2));
    style = { width: `${100 / w}%`, height: `${100 / h}%`, left: `${(-x / w) * 100}%`, top: `${(-y / h) * 100}%` };
  }
  return <Img path={apiPath`/events/${e.id}/snapshot.jpg`} alt="" style={style} />;
}

/** Download-Link. In der Demo gibt es keine Dateien. */
export function Download({ path, className, name, children, label }: { path: string; className?: string; name?: string; children: ReactNode; label?: string }) {
  if (DEMO) return <button type="button" className={className} aria-label={label} title={label} onClick={(e) => { e.stopPropagation(); toast(t("The demo has no files to download.")); }}>{children}</button>;
  return <a className={className} href={`/api${path}`} download={name} aria-label={label} title={label} onClick={(e) => e.stopPropagation()}>{children}</a>;
}
