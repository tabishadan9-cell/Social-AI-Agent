import { lazy, Suspense, useEffect, useState } from "react";

import { errorText, request, send } from "@/services/api";
import type { Platform } from "@/store/dashboard-data";

const ProviderChart = lazy(()=>import("./provider-chart"));

const labels = {likes:"Likes",reactions:"Reactions",comments:"Comments",shares:"Shares",
  impressions:"Impressions",reach:"Reach",clicks:"Clicks",views:"Views",followers:"Followers"} as const;
type Metric = keyof typeof labels;
type Period = "daily"|"weekly"|"monthly";
type Metrics = { counts:Partial<Record<Metric,number|null>>; rates:{reach:number|null;impressions:number|null}; engagements:number|null; sentiment?:Record<string,number>|null };
type Report = {
  posts:{post_id:string;account_id:string;platform:Platform;title:string;automation_name?:string|null;metrics:Metrics}[];
  cohorts:{platform:Platform;sample:number;median_rate:number;method:"impressions"|"reach";components:string[];highest:{post_id:string;title:string}[];lowest:{post_id:string;title:string}[]}[];
  trends:{platform:Platform;day:string;metrics:Metrics}[];
  follower_history:{account_id:string;collected_at:string;followers:number}[];
  changes:{platform:Platform;metric:Metric;matched_deliveries:number;delta:number;percentage:number|null}[]; collection_errors:{account_id:string;error:string}[];
  publishing_windows:{platform:Platform;weekday:number;time:string;observations:number}[];
  comparison_window:string;
  recommendations:Record<string,string[]>;
  recommendation_status?:string;
};

export function ProviderAnalytics({ platform, compact=false }:{platform?:Platform;compact?:boolean}) {
  const [period,setPeriod] = useState<Period>("weekly");
  const [metric,setMetric] = useState<Metric>("impressions");
  const [report,setReport] = useState<Report|null>(null);
  const [error,setError] = useState("");
  const [queued,setQueued] = useState(false);
  useEffect(()=>{
    const controller = new AbortController();
    let timer:number;
    async function read() {
      try {
        const result = await request<Report>("/analytics/reports/"+period,{signal:controller.signal});
        if (!controller.signal.aborted) {setReport(result);setError("");}
      } catch (failure) {
        if (!controller.signal.aborted) setError(errorText(failure));
      }
      if (!controller.signal.aborted) timer=window.setTimeout(read,12000);
    }
    void read();
    return ()=>{controller.abort();window.clearTimeout(timer);};
  },[period]);

  async function refresh(){
    try {
      await send("/analytics/reports/"+period);
      setQueued(true);
    } catch(failure) {setError(errorText(failure));}
  }

  if (!report) return <section className="analytics-panel"><h2>Platform performance</h2>
    <p role={error?"alert":"status"}>{error || "Loading platform analytics…"}</p></section>;

  const posts = report.posts.filter(item=>!platform || item.platform===platform);
  const metricKeys:Metric[] = ["impressions","reach","views","likes","reactions","comments","shares","clicks"];
  const totals = metricKeys.map(key=>{
    const available = posts.flatMap(post=>{const value=post.metrics.counts[key];return value==null?[]:[value];});
    return {key,value:available.length ? available.reduce((sum,value)=>sum+value,0) : null,coverage:available.length};
  });
  const days = new Map<string,{value:number; posts:number}>();
  for (const observation of report.trends) {
    if (platform && observation.platform!==platform) continue;
    const value=observation.metrics.counts[metric];
    if (value==null) continue;
    const entry=days.get(observation.day) ?? {value:0,posts:0};
    days.set(observation.day,{value:entry.value+value,posts:entry.posts+1});
  }
  const chartData = [...days].sort(([left],[right])=>left.localeCompare(right)).map(([day,value])=>({day,...value}));
  const weekdays = ["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"];
  const recommendations = Object.entries(report.recommendations).filter(([,notes])=>notes.length>0);
  return <section className="analytics-panel provider-performance" aria-label="Platform performance">
    <header><h2>Platform performance</h2>{!compact && <select aria-label="Report period" value={period}
      onChange={event=>{setPeriod(event.target.value as Period);setQueued(false);}}>
      <option value="daily">Last 24 hours</option><option value="weekly">Last 7 days</option><option value="monthly">Last 30 days</option>
    </select>}</header>
    {error && <p role="alert">{error}</p>}
    {compact && posts.length>0 && <ul>{[...new Set(posts.map(item=>item.platform))].map(channel=>
      <li key={channel}>{channel} · {posts.filter(item=>item.platform===channel).length} measured deliveries</li>)}</ul>}
    {!compact && posts.length>0 && <div className="provider-metrics">{totals.map(item=><div key={item.key}>
      <strong>{item.value?.toLocaleString() ?? "—"}</strong><span>{labels[item.key]}</span>
      <small>{item.coverage ? item.coverage+" measured deliveries" : "Unavailable"}</small>
    </div>)}</div>}{!posts.length && <p>Measurements appear after the first published posts have been collected.</p>}
    {!compact && <>
      <label>Chart metric <select value={metric} onChange={event=>setMetric(event.target.value as Metric)}>
        {metricKeys.map(key=><option key={key} value={key}>{labels[key]}</option>)}
      </select></label>
      {chartData.length>0 && <div className="provider-chart" aria-label={labels[metric]+" in daily snapshots"}>
        <Suspense fallback={<p>Loading chart…</p>}><ProviderChart data={chartData} label={labels[metric]}/></Suspense>
        <p>Daily values reflect the cumulative metrics reported by measured deliveries on each date.</p>
      </div>}
      {posts.length>0 && <details><summary>Published post measurements</summary><ul>{posts.map(post=><li key={post.post_id+post.account_id}>
        <strong>{post.title}</strong> · {post.platform}{post.automation_name && <> · {post.automation_name}</>} · {post.metrics.engagements ?? "Unavailable"} measured engagements
        {post.metrics.rates.impressions!=null && <> · {post.metrics.rates.impressions}% by impressions</>}
        {post.metrics.rates.reach!=null && <> · {post.metrics.rates.reach}% by reach</>}
        {post.metrics.sentiment && <> · Comment sample {Object.entries(post.metrics.sentiment).map(([type,total])=>type+" "+total).join(", ")}</>}
      </li>)}</ul></details>}
      {report.cohorts.some(item=>item.sample>=3 && (!platform || item.platform===platform)) && <details><summary>Comparable posts</summary>
        {report.cohorts.filter(item=>item.sample>=3 && (!platform || item.platform===platform)).map(cohort=>
          <section key={cohort.platform+cohort.method+cohort.components.join(",")}>
            <p>{cohort.platform} · {cohort.sample} measured deliveries · {cohort.median_rate}% median by {cohort.method} ({cohort.components.join(", ")})</p>
            <p>Highest rates · {cohort.highest.map(post=>post.title).join(", ")}</p>
            {cohort.lowest.length>0 && <p>Lowest rates · {cohort.lowest.map(post=>post.title).join(", ")}</p>}
          </section>)}
      </details>}
      {report.changes.some(item=>!platform || item.platform===platform) && <details><summary>Changes in matched deliveries</summary>
        <ul>{report.changes.filter(item=>!platform || item.platform===platform).map(item=>
          <li key={item.platform+item.metric}>{labels[item.metric]} · {item.delta>=0?"+":""}{item.delta.toLocaleString()}
            {item.percentage==null?"":(" ("+item.percentage+"%)")} across {item.matched_deliveries} deliveries</li>)}</ul></details>}
      {report.follower_history.length>0 && <details><summary>Follower history</summary><ul>{report.follower_history.slice(-20).map(row=>
        <li key={row.account_id+row.collected_at}>{new Date(row.collected_at).toLocaleDateString()} · {row.followers.toLocaleString()} followers</li>
      )}</ul></details>}
      {report.publishing_windows.filter(item=>!platform || item.platform===platform).length>0 && <details>
        <summary>Publishing windows</summary><ul>{report.publishing_windows.filter(item=>!platform || item.platform===platform).map(item=>
          <li key={item.platform+item.weekday+item.time}>{item.platform} · {weekdays[item.weekday]} {item.time} · {item.observations} observations</li>
        )}</ul>
      </details>}
      <details open={recommendations.length>0 || undefined}><summary>Recommendations</summary>
        {recommendations.length ? recommendations.map(([agent,notes])=><section key={agent}><h3>{agent}</h3>
          <ul>{notes.map(note=><li key={note}>{note}</li>)}</ul></section>) : <p>{report.recommendation_status || "Recommendations require comparable published posts."}</p>}
        <p>Comparisons use observations collected {report.comparison_window}.</p>
        <button className="dash-text-button" onClick={()=>void refresh()}>Generate report</button>
        {queued && <p role="status">Report queued. This page refreshes automatically.</p>}
      </details>
      {report.collection_errors.length>0 && <details><summary>Collection issues</summary>
        <ul>{report.collection_errors.map(({account_id,error})=><li key={account_id+error}>{error}</li>)}</ul>
      </details>}
    </>}
  </section>;
}
