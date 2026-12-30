import { useEffect, useState } from "react";
import { errorText, request, send } from "@/services/api";
import type { HistoryRemoval } from "./automation-panel";

type Delivery = {
  post_id:string; account_id:string; platform:string; status:string;
  external_id:string|null; post_url:string|null; published_at:string|null; error:string|null;
};

export function PublishingStatus({ titles, refresh, onRemove }: {
  titles:Record<string,string>; refresh:()=>Promise<unknown>; onRemove?:(request:HistoryRemoval)=>void;
}) {
  const endpoint = onRemove ? "/publishing?history=true" : "/publishing";
  const [deliveries,setDeliveries] = useState<Delivery[]>([]);
  const [checking,setChecking] = useState(false);
  const [message,setMessage] = useState("");
  useEffect(()=>{
    const controller = new AbortController();
    let timer:number;
    let previous:string|undefined;
    async function check(){
      try {
        const response = await request<{deliveries:Delivery[]}>(endpoint,{signal:controller.signal});
        if (controller.signal.aborted) return;
        setDeliveries(response.deliveries);
        const fingerprint = JSON.stringify(response.deliveries);
        if (previous!==undefined && previous!==fingerprint) await refresh();
        previous = fingerprint;
      } catch {
        // Keep the last successful results visible during a temporary disconnect.
      }
      if (!controller.signal.aborted) timer = window.setTimeout(check,5000);
    }
    void check();
    return ()=>{controller.abort();window.clearTimeout(timer);};
  },[refresh, endpoint]);

  async function verify(item:Delivery){
    setChecking(true);
    setMessage("");
    try {
      await send("/publishing/results/"+encodeURIComponent(item.post_id)+"/"+encodeURIComponent(item.account_id)+"/verify");
      const response = await request<{deliveries:Delivery[]}>(endpoint);
      setDeliveries(response.deliveries);
      await refresh();
    } catch(error) {setMessage(errorText(error));}
    finally {setChecking(false);}
  }
  if (!deliveries.length) return null;
  return <section className="dash-panel calendar-plan-view" aria-label="Publishing activity">
    <h3>Publishing activity</h3>{message && <p role="alert">{message}</p>}
    <ul>{deliveries.slice(0,8).map(item=><li key={JSON.stringify([item.post_id,item.account_id])}>
      <strong>{titles[item.post_id] ?? item.platform}</strong>
      <p>{item.platform} · {item.status==="uncertain" ? "Needs verification" : item.status}</p>
      {item.published_at && <time dateTime={item.published_at}>{new Date(item.published_at).toLocaleString()}</time>}
      {item.post_url && <p><a href={item.post_url} target="_blank" rel="noreferrer">View published post</a></p>}
      {item.error && <p>{item.error}</p>}
      {onRemove && ["published","failed"].includes(item.status) && <button className="history-delete"
        aria-label={"Delete publishing entry for " + (titles[item.post_id] ?? item.platform)}
        onClick={()=>onRemove({kind:"delivery",post_id:item.post_id,account_id:item.account_id})}>Delete</button>}
      {item.status==="uncertain" && item.external_id && <button className="dash-text-button" disabled={checking} onClick={()=>void verify(item)}>Recheck publication</button>}
    </li>)}</ul>
  </section>;
}
