import { errorText, request, send } from "@/services/api";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { BarChart3, CalendarDays, Check, ChevronRight, Eye, EyeOff, Link2, LockKeyhole, MoreHorizontal, Plus, Rocket, ShieldCheck, TrendingUp, Users, X } from "lucide-react";
import { ChannelBadge } from "./create-post-page";
import { platforms, type Platform, type Post } from "@/store/dashboard-data";
import "./accounts-page.css";

export type SocialAccount = {
  id: string;
  platform: Platform;
  username: string;
  displayName: string;
  enabled: boolean;
  followers: number;
  growth: number;
  permissions: { post: boolean; schedule: boolean; analytics: boolean };
};

const permissionLabels = { post: "Post", schedule: "Schedule", analytics: "Analytics" };
const permissionKeys = Object.keys(permissionLabels) as (keyof typeof permissionLabels)[];
const defaultPermissions = { post: true, schedule: true, analytics: true };
const starter: [Platform, string, number, number][] = [
  ["LinkedIn", "Muhammad Tabish Adan", 24300, 18.7],
  ["Facebook", "Tabish Adan", 12100, 9.4],
  ["Instagram", "@tabish_adan", 8600, 32.1],
  ["X (Twitter)", "@TabishAdan", 3700, 11.9],
];
const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const handle = (username: string) => username.trim().replace(/^@/, "").toLowerCase();

export function previewAccounts(legacy: Record<Platform, boolean>): SocialAccount[] {
  return starter.map(([platform, username, followers, growth]) => ({
    id: platform, platform, username, displayName: "Muhammad Tabish Adan", enabled: legacy[platform],
    followers, growth, permissions: { ...defaultPermissions },
  }));
}

type AccountAnalytics = {
  follower_history: { account_id: string; collected_at: string; followers: number }[];
  posts: { account_id: string; metrics: { engagements: number | null } }[];
};

type Editor = { kind: "add" } | { kind: "edit" | "remove"; account: SocialAccount };

function AccountDialog({ editor, accounts, close, save, remove }: {
  editor: Editor; accounts: SocialAccount[]; close: () => void;
  save: (account: SocialAccount) => void; remove: (id: string) => void;
}) {
  const previous = editor.kind === "add" ? undefined : editor.account;
  const dialog = useRef<HTMLDialogElement>(null);

  const [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (editor.kind === "remove") { remove(editor.account.id); return; }
    const data = new FormData(event.currentTarget);
    const platform = String(data.get("platform")) as Platform;
    const username = String(data.get("username")).trim();
    if (!platforms.includes(platform) || !handle(username) || !/^[\p{L}\p{N}_.@ -]+$/u.test(username)) {
      setError("Enter a valid username using letters, numbers, spaces, periods, hyphens, or underscores.");
      return;
    }
    if (accounts.some(account => account.id !== previous?.id && account.platform === platform && handle(account.username) === handle(username))) {
      setError("This username is already listed for that platform.");
      return;
    }
    save({
      id: previous?.id ?? crypto.randomUUID(), platform, username,
      displayName: String(data.get("displayName")).trim() || username,
      enabled: previous?.enabled ?? true, followers: previous?.followers ?? 0, growth: previous?.growth ?? 0,
      permissions: { post: data.has("post"), schedule: data.has("schedule"), analytics: data.has("analytics") },
    });
  }

  const title = editor.kind === "add" ? "Add Account" : editor.kind === "remove" ? "Remove Account" : "Edit Account";
  return <dialog ref={dialog} className="dash-modal accounts-dialog" aria-labelledby="account-dialog-title" onClose={close}>
    <header><h2 id="account-dialog-title">{title}</h2><button className="dash-icon-button" onClick={close} aria-label="Close dialog"><X/></button></header>
    <form className="dash-form" onSubmit={submit} onChange={() => setError("")}>
      {editor.kind === "remove" ? <p>Remove {editor.account.username} from {editor.account.platform} in this preview?</p> : <>
        <label>Platform<select name="platform" defaultValue={previous?.platform ?? platforms[0]}>{platforms.map(platform => <option key={platform}>{platform}</option>)}</select></label>
        <label>Username<input name="username" autoComplete="off" defaultValue={previous?.username} required maxLength={64} placeholder="e.g. @yourhandle"/></label>
        <label>Display name (optional)<input name="displayName" defaultValue={previous?.displayName} maxLength={80}/></label>

        <fieldset><legend>Permissions</legend><div>{permissionKeys.map(key => <label key={key}><input type="checkbox" name={key} defaultChecked={(previous?.permissions ?? defaultPermissions)[key]}/>{permissionLabels[key]}</label>)}</div></fieldset>
        {error && <p className="accounts-error" role="alert">{error}</p>}
      </>}
      <div className="dash-modal__buttons"><button type="button" className="dash-text-button" onClick={close}>Cancel</button><button className="dash-primary" type="submit">{editor.kind === "add" ? "Add account" : editor.kind === "remove" ? "Remove account" : "Save changes"}</button></div>
    </form>
  </dialog>;
}

export function AccountsPage({ accounts, posts, save, remove, toggle }: {
  accounts: SocialAccount[]; posts: Post[]; save: (account: SocialAccount) => Promise<boolean>;
  remove: (id: string) => Promise<boolean>; toggle: (account: SocialAccount) => void;
}) {
  const [editor, setEditor] = useState<Editor | null>(null);
  const [menu, setMenu] = useState<string | null>(null);
  const completion = useRef<Promise<unknown>|null>(null);
  const [connected, setConnected] = useState<string[]>([]);
  const [connectionMessage, setConnectionMessage] = useState("");
  const [connectionBusy, setConnectionBusy] = useState(false);
  const [analytics, setAnalytics] = useState<AccountAnalytics | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    void request<AccountAnalytics>("/analytics/reports/monthly", { signal: controller.signal })
      .then(report => { if (!controller.signal.aborted) setAnalytics(report); })
      .catch(() => { /* Metrics remain unavailable during a failed read. */ });
    return () => controller.abort();
  }, []);
  useEffect(()=>{
    const params = new URLSearchParams(window.location.search);
    const result = params.get("connection");
    const linkedin = params.get("linkedin");
    let cancelled = false;
    async function load() {
      try {
        if (linkedin === "complete") {
          setConnectionBusy(true);
          completion.current ??= send("/publishing/linkedin/complete");
          const verified = await completion.current as { name?: string; publishing_scope?: boolean };
          const identity = verified.name ? ` for ${verified.name}` : "";
          const scope = verified.publishing_scope ? "sharing permission verified; live posting off" : "profile access only";
          if (!cancelled) setConnectionMessage(`LinkedIn connection verified${identity} (${scope}).`);
        } else if (linkedin) {
          if (!cancelled) setConnectionMessage("LinkedIn authorization was not completed.");
        } else if (result === "complete") {
          completion.current ??= send("/publishing/x/complete");
          await completion.current;
          if (!cancelled) setConnectionMessage("X account connected.");
        } else if (!cancelled && result) {
          setConnectionMessage(result==="success" ? "X account connected." : "X authorization was not completed.");
        }
        const response = await request<{connected_profiles:string[]}>("/publishing");
        if (!cancelled) setConnected(response.connected_profiles);
      } catch (error) {
        if (!cancelled) setConnectionMessage(errorText(error));
      } finally {
        if (!cancelled) {
          setConnectionBusy(false);
          if (result || linkedin) {
            params.delete("connection");
            params.delete("linkedin");
            const query = params.toString();
            window.history.replaceState(null, "", window.location.pathname + (query ? "?" + query : "") + window.location.hash);
          }
        }
      }
    }
    void load();
    return ()=>{cancelled=true;};
  },[]);

  async function changeConnection(account:SocialAccount, reconnectForSharing = false) {
    setConnectionBusy(true);
    setConnectionMessage("");
    try {
      if (connected.includes(account.id) && !reconnectForSharing) {
        const response = await fetch("/api/v1/publishing/connections/"+encodeURIComponent(account.id), {method:"DELETE"});
        if (!response.ok) throw new Error("The connection could not be removed.");
        setConnected(items=>items.filter(id=>id!==account.id));
        setConnectionMessage("Connection removed from this workspace.");
      } else {
        const provider = account.platform === "LinkedIn" ? "linkedin" : "x";
        const scope = reconnectForSharing ? "?publishing=true" : "";
        const response = await send<{url:string}>(`/publishing/${provider}/${encodeURIComponent(account.id)}/authorize${scope}`);
        window.location.assign(response.url);
      }
    } catch(error) {setConnectionMessage(errorText(error));}
    finally {setConnectionBusy(false);}
  }
  const active = accounts.filter(account => account.enabled && connected.includes(account.id));
  const followerCounts = new Map<string, number>();
  const growthRates = new Map<string, number>();
  for (const account of active) {
    const history = (analytics?.follower_history ?? []).filter(row => row.account_id === account.id)
      .sort((first, last) => first.collected_at.localeCompare(last.collected_at));
    const latest = history.at(-1);
    if (latest) {
      followerCounts.set(account.id, latest.followers);
      const first = history[0];
      if (history.length > 1 && first.followers > 0) {
        growthRates.set(account.id, (latest.followers - first.followers) / first.followers * 100);
      }
    }
  }
  const followers = [...followerCounts.values()].reduce((sum, count) => sum + count, 0);
  const engagements = (analytics?.posts ?? []).flatMap(post =>
    active.some(account => account.id === post.account_id) && post.metrics.engagements !== null
      ? [post.metrics.engagements] : []);
  const next = posts.filter(post => post.status === "Scheduled").sort((a,b) => a.date.localeCompare(b.date));
  const nextTime = next[0] ? new Date(next[0].date).toLocaleTimeString("en-US", { hour:"numeric", minute:"2-digit" }) : "";
  const stats = [
    { title: "Connected Accounts", value: active.length + " / " + accounts.length, note: active.length ? "Active" : "Ready to connect", icon: Users },
    { title: "Total Followers", value: followerCounts.size ? compact.format(followers) : "—", note: followerCounts.size ? `${followerCounts.size} of ${active.length} accounts measured` : "Platform data unavailable", icon: BarChart3 },
    { title: "Total Engagement", value: engagements.length ? compact.format(engagements.reduce((sum, count) => sum + count, 0)) : "—", note: engagements.length ? "Measured posts · last 30 days" : "Platform data unavailable", icon: Rocket },
    { title: "Scheduled Posts", value: next.length, note: nextTime ? "Next: " + nextTime : "No scheduled posts", icon: CalendarDays },
  ];

  useEffect(() => {
    if (!menu) return;
    const onClick = (event: PointerEvent) => { if (!(event.target instanceof Element && event.target.closest(".accounts-options"))) setMenu(null); };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      document.getElementById("account-options-" + menu)?.focus();
      setMenu(null);
    };
    document.addEventListener("pointerdown", onClick);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("pointerdown", onClick); document.removeEventListener("keydown", onKey); };
  }, [menu]);

  return <div className="accounts-page">
    <section className="accounts-stats" aria-label="Account overview">{stats.map(({ title, value, note, icon: Icon }) => <article className="accounts-stat" key={title}><span className="accounts-stat-icon"><Icon/></span><div><h2>{title}</h2><strong>{value}</strong><small>{note}</small></div></article>)}</section>
    <section className="accounts-panel" aria-labelledby="connected-accounts-title">
      <header><h2 id="connected-accounts-title"><Users/> Connected Accounts</h2><div><span className="accounts-oauth"><ShieldCheck/> Workspace profiles</span><button className="dash-primary" onClick={() => setEditor({ kind:"add" })}><Plus/> Add Account</button></div></header>
      <div className="accounts-list">{accounts.map(account => <article className="accounts-row" key={account.id}>
        <div className="accounts-identity"><ChannelBadge channel={account.platform}/><span className="accounts-avatar" aria-hidden="true">{account.displayName.replace(/^@/, "").slice(0,1).toUpperCase()}</span><div><h3>{account.platform}</h3><small title={account.username}>{account.username}</small></div></div>
        <span className="accounts-status" data-enabled={account.enabled}>{account.enabled ? "Connected" : "Disconnected"}</span>
        <div className="accounts-metric"><strong><Users/> {followerCounts.has(account.id) ? compact.format(followerCounts.get(account.id)!) : "—"}</strong><small>Followers</small></div>
        <div className="accounts-metric accounts-growth"><strong><TrendingUp/> {growthRates.has(account.id) ? `${growthRates.get(account.id)!.toFixed(1)}%` : "—"}</strong><small>Last 30 days</small></div>
        <div className="accounts-permissions"><strong>Permissions</strong><div>{permissionKeys.map(key => <span key={key} data-granted={account.permissions[key]}>{account.permissions[key] ? <Check/> : <X/>}{permissionLabels[key]}</span>)}</div></div>
        <div className="accounts-controls"><div className="accounts-options"><button id={"account-options-" + account.id} type="button" aria-label={"Options for " + account.username} aria-expanded={menu === account.id} className="accounts-more" onClick={() => setMenu(menu === account.id ? null : account.id)}><MoreHorizontal/></button>
          {menu === account.id && <div className="accounts-menu"><button onClick={() => { setMenu(null); setEditor({ kind:"edit", account }); }}>Edit account <ChevronRight/></button><button onClick={() => { toggle(account); setMenu(null); }}>{account.enabled ? "Disconnect" : "Reconnect"}</button><button onClick={() => { setMenu(null); setEditor({ kind:"remove", account }); }}>Remove account</button></div>}
        </div><button type="button" className="accounts-switch" role="switch" aria-checked={account.enabled} aria-label={"Connection for " + account.username} onClick={() => toggle(account)}><span/></button></div>
      </article>)}</div>
      {!accounts.length && <p className="accounts-empty">Add an account to get started.</p>}
    </section>
    <section className="dash-panel calendar-plan-view" aria-label="Publishing connections">
      <h3>Publishing connections</h3>
      {connectionMessage && <p role="status">{connectionMessage}</p>}
      {accounts.map(account=><div key={account.id}>
        <strong>{account.platform} · {account.displayName}</strong>
        <p>{connected.includes(account.id) ? "OAuth connected" : "OAuth connection required"}</p>
        {(connected.includes(account.id) || account.platform==="X (Twitter)" || account.platform==="LinkedIn") && <button className="dash-text-button" disabled={connectionBusy}
          onClick={()=>void changeConnection(account)}>{connected.includes(account.id) ? "Disconnect" : account.platform === "LinkedIn" ? "Connect LinkedIn" : "Connect X"}</button>}
        {account.platform === "LinkedIn" && connected.includes(account.id) && <button className="dash-text-button"
          disabled={connectionBusy} onClick={() => void changeConnection(account, true)}>Reconnect for sharing</button>}
      </div>)}
    </section>
    <section className="accounts-security"><ShieldCheck/><div><h2>Secure &amp; Official Connection</h2><p>Connect LinkedIn and X through their official authorization pages. Follower and engagement data appears when a platform grants analytics access.</p></div><div className="accounts-lock-scene" aria-hidden="true"><span/><LockKeyhole/></div></section>
    {editor && <AccountDialog editor={editor} accounts={accounts} close={() => setEditor(null)} save={async account => { if(await save(account))setEditor(null); }} remove={async id => { if(await remove(id))setEditor(null); }}/>}
  </div>;
}
