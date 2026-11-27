import { useEffect, useRef, useState } from "react";
import { t } from "../i18n";
import type { PlayClock } from "../player";
import { recorded } from "./api";
import { render } from "./world";

/** Ersetzt in der Demo den Videoplayer: gleiche Uhr, gezeichnete Bilder. */
export default function DemoPlayer({ cam, clock }: { cam: number; clock?: PlayClock }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const [gap, setGap] = useState(false);
  useEffect(() => {
    let raf = 0, last = 0;
    const loop = (ts: number) => {
      raf = requestAnimationFrame(loop);
      if (ts - last < 60 || document.hidden || !ref.current) return; // rund 15 Bilder pro Sekunde, wie eine Kamera
      last = ts;
      const t = clock ? clock.now() : Date.now() / 1000, none = !!clock && !recorded(cam, t);
      setGap(none);
      if (!none) render(ref.current, cam, t, !clock);
    };
    if (ref.current) render(ref.current, cam, clock ? clock.now() : Date.now() / 1000, !clock);
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [cam, clock]);
  return <><canvas ref={ref} className="cam" style={gap ? { visibility: "hidden" } : undefined} />{gap && <div className="tile-msg">{t("No recording. This camera only records during events.")}</div>}</>;
}
