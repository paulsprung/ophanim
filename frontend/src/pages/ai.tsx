import { plural, t } from "../i18n";
import { Copy, Plus } from "lucide-react";
import { useState } from "react";
import { api, apiPath, fDateTime, fDay } from "../api";
import { ask, CertFingerprint, Check, Dialog, Empty, Field, toast, useBusy, useLoad, Section } from "../ui";
import { Select } from "../fields";

interface Token { id: number; name: string; hint: string; owner: string; scopes: string[]; allowed_nets: string[]; expires_at: number | null; last_used: number | null; last_ip: string; calls: number }
interface Data { enabled: boolean; url: string; scopes: Record<string, string>; tokens: Token[] }
const NAMES: Record<string, string> = { read: t("Read"), people: t("Personal data"), images: t("Images"), control: t("Control") };

export default function AiPage() {
  const { data, reload } = useLoad<Data>("/mcp/tokens");
  const [add, setAdd] = useState(false);
  const [f, set] = useState({ name: "", scopes: ["read"], nets: "", days: 90 });
  const [token, setToken] = useState("");
  const [busy, run] = useBusy();
  if (!data) return null;
  const config = JSON.stringify({ mcpServers: { ophanim: { type: "http", url: data.url, headers: { Authorization: `Bearer ${token || "oph_…"}` } } } }, null, 2);
  // Über https, sobald diese Seite schon darüber läuft.
  const rootCert = (() => {
    try { const u = new URL(data.url); return location.protocol === "https:" ? `https://${u.protocol === "https:" ? u.host : u.hostname}/ophanim-root.crt` : `http://${u.hostname}/ophanim-root.crt`; } catch { return "/ophanim-root.crt"; }
  })();
  const copy = (text: string, msg: string) => navigator.clipboard.writeText(text).then(() => toast(msg)).catch(() => toast(t("Copying is not allowed here. Select the text by hand.")));
  return (
    <div className="page-in narrow">
      <div className="page-head"><h1>{t("AI access")}</h1><button className="btn primary" onClick={() => { set({ name: "", scopes: ["read"], nets: "", days: 90 }); setToken(""); setAdd(true); }}><Plus size={18} />{t("Create key")}</button></div>
      <Section title={t("Access")} about={t("Every call is recorded in the audit log. Deleting, exporting and user management are blocked.")}>
      <div className="settings"><label className="setting"><div>{t("MCP access")}<small>{t("When off, all keys are rejected.")}</small></div>
        <input id="mcp-on" type="checkbox" role="switch" className="switch" checked={data.enabled} onChange={(e) => run(async () => { await api("/settings", "PUT", { mcp_enabled: e.target.checked }); await reload(); toast(e.target.checked ? t("AI access is on.") : t("AI access is off.")); })} /></label></div>
      </Section>
      <Section flush title={t("Keys")}>
      {!data.tokens.length ? <Empty title={t("No keys yet")}><p>{t("One key per application.")}</p><button className="btn primary" onClick={() => { set({ name: "", scopes: ["read"], nets: "", days: 90 }); setToken(""); setAdd(true); }}><Plus size={18} />{t("Create key")}</button></Empty> : (
        <div className="scroll-x"><table className="list tokens"><thead><tr><th>{t("Name")}</th><th>{t("Permissions")}</th><th className="opt">{t("Networks")}</th><th className="opt">{t("Last used")}</th><th>{t("Valid until")}</th><th /></tr></thead><tbody>{data.tokens.map((tok) => (
          <tr key={tok.id}><td><b>{tok.name}</b><div className="muted small nowrap"><code className="hint">{tok.hint}…</code> {t("by {owner}", { owner: tok.owner })}</div></td><td><div className="chips">{tok.scopes.map((s) => <span key={s} className={`tag ${s === "control" ? "yellow" : ""}`}>{NAMES[s] ?? s}</span>)}</div></td>
            <td className="opt">{tok.allowed_nets.join(", ") || t("All")}</td><td className="opt num">{tok.last_used ? <><span className="nowrap">{fDateTime(tok.last_used, { seconds: false })}</span><div className="muted small" title={tok.last_ip ? t("Last from {ip}", { ip: tok.last_ip }) : undefined}>{plural(tok.calls, "{n} call", "{n} calls")}</div></> : t("Never")}</td>
            <td className="num nowrap">{!tok.expires_at ? t("Unlimited") : tok.expires_at < Date.now() / 1000 ? <span className="tag red">{t("Expired")}</span> : fDay(tok.expires_at)}</td>
            <td><div className="row end"><button className="btn quiet danger" onClick={async () => (await ask(t("Delete key?"), t("“{name}” loses access immediately.", { name: tok.name }), t("Delete key"))) && run(async () => { await api(apiPath`/mcp/tokens/${tok.id}`, "DELETE"); await reload(); })}>{t("Delete")}</button></div></td></tr>))}</tbody></table></div>)}
      </Section>
      <Section title={t("Connect")} about={t("Streamable HTTP with the key as a bearer token.")} action={<button className="btn" onClick={() => copy(config, t("Configuration copied."))}><Copy size={16} />{t("Copy")}</button>}>
        <pre className="code">{config}</pre>
        <div className="certnote">
          <p>{t("If Ophanim uses its own certificate, install the root certificate on the computer running the AI, or point the application at the file:")} <a href={rootCert} download>ophanim-root.crt</a></p>
          <CertFingerprint />
          <pre className="code">{`# Python
SSL_CERT_FILE=/path/to/ophanim-root.crt
# Node.js
NODE_EXTRA_CA_CERTS=/path/to/ophanim-root.crt`}</pre>
        </div></Section>
      {add && <Dialog title={token ? t("Copy key") : t("Create key")} onClose={() => setAdd(false)}>
        {token ? <>
          <p>{t("Copy the key now. It is shown only once.")}</p>
          <input id="mcp-token" className="input code-in" readOnly value={token} onFocus={(e) => e.target.select()} />
          <div className="dlg-foot"><button className="btn" onClick={() => copy(config, t("Configuration copied."))}><Copy size={16} />{t("Copy configuration")}</button><button className="btn" onClick={() => copy(token, t("Key copied."))}><Copy size={16} />{t("Copy key")}</button><button className="btn primary" onClick={() => setAdd(false)}>{t("Done")}</button></div>
        </> : <form className="stack" onSubmit={(e) => { e.preventDefault(); run(async () => { const r = await api("/mcp/tokens", "POST", { name: f.name, scopes: f.scopes, days: f.days, allowed_nets: f.nets.split(/[\s,]+/).filter(Boolean) }); setToken(r.token); await reload(); }); }}>
          <Field label={t("Name")}><input id="mcp-name" className="input" required maxLength={40} value={f.name} onChange={(e) => set({ ...f, name: e.target.value })} /></Field>
          <div className="stack tight"><span className="legend">{t("What can the AI do?")}</span>{Object.entries(data.scopes).map(([k, v]) => <Check key={k} label={NAMES[k] ?? k} hint={v} checked={f.scopes.includes(k)} onChange={(on) => set({ ...f, scopes: on ? [...f.scopes, k] : f.scopes.filter((x) => x !== k) })} />)}</div>
          {f.scopes.includes("images") && <div className="note warn">{t("Images of people are sent to the AI. Use this only with a model you host yourself.")}</div>}
          {f.scopes.includes("control") && <div className="note warn">{t("The AI can arm the system, restart cameras and change settings.")}</div>}
          <div className="cols"><Field label={t("Only from these networks")} hint={t("Leave empty to allow any network.")}><input id="mcp-nets" className="input" placeholder="10.0.20.5, 10.0.30.0/24" value={f.nets} onChange={(e) => set({ ...f, nets: e.target.value })} /></Field>
            <Field label={t("Valid for")}><Select id="mcp-days" label={t("Valid for")} value={f.days} onChange={(v) => set({ ...f, days: v })} options={[{ value: 30, label: t("{n} days", { n: 30 }) }, { value: 90, label: t("{n} days", { n: 90 }) }, { value: 365, label: t("1 year") }, { value: 0, label: t("Unlimited") }]} /></Field></div>
          <div className="dlg-foot"><button type="button" className="btn" onClick={() => setAdd(false)}>{t("Cancel")}</button><button className="btn primary" disabled={busy || !f.scopes.length}>{t("Create key")}</button></div>
        </form>}
      </Dialog>}
    </div>
  );
}
