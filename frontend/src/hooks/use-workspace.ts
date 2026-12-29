import { writingModels } from "@/store/settings-data";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorText, request, send, type StudioRemoval, type Workspace, type WorkspacePatch } from "@/services/api";

const empty:Workspace = { version:0, posts:[], accounts:[], preferences:null, assets:[], agentSettings:null, accountNotice:"", unread:false };

export function useWorkspace(onUnauthorized:()=>void) {
  const [state,setState] = useState(empty);
  const [busy,setBusy] = useState(true);
  const [error,setError] = useState("");
  const snapshot = useRef(empty);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const unauthorized = useRef(onUnauthorized);
  unauthorized.current=onUnauthorized;

  const apply = useCallback((next:Workspace)=>{
    if(next.version>=snapshot.current.version) {
      const preferences = next.preferences;
      if (preferences && !writingModels.includes(preferences.model.name)) {
        next = { ...next, preferences: {
          ...preferences, model: { ...preferences.model, name: writingModels[0] },
        }};
      }
      snapshot.current=next;
      setState(next);
    }
    return snapshot.current;
  },[]);
  const refresh = useCallback(async()=>{
    try { const next=await request<Workspace>("/workspace"); setError(""); return apply(next); }
    catch(failure) {
      if(failure instanceof ApiError && failure.status===401) unauthorized.current();
      setError(errorText(failure));
      throw failure;
    } finally { setBusy(false); }
  },[apply]);
  useEffect(()=>{void refresh().catch(()=>{});},[refresh]);
  useEffect(()=>{
    const focus=()=>{void refresh().catch(()=>{});};
    window.addEventListener("focus",focus);
    return()=>window.removeEventListener("focus",focus);
  },[refresh]);

  const commit = useCallback((patch:(current:Workspace)=>WorkspacePatch)=>{
    const update = queue.current.then(async()=>{
      let state=snapshot.current;
      for(let attempt=0;attempt<2;attempt++){
        try {
          return apply(await send<Workspace>("/workspace",{version:state.version,...patch(state)},"PATCH"));
        } catch(failure) {
          if(failure instanceof ApiError && failure.status===401) unauthorized.current();
          if(!(failure instanceof ApiError && failure.status===409 && attempt===0)) throw failure;
          state=await refresh();
        }
      }
      throw new Error("Workspace changed. Retry your update.");
    });
    queue.current=update.catch(()=>{});
    return update;
  },[apply,refresh]);
  const remove = useCallback((removal:StudioRemoval)=>{
    const update = queue.current.then(async()=>{
      try {
        return apply(await send<Workspace>("/workspace/removals", removal));
      } catch(failure) {
        if(failure instanceof ApiError && failure.status===401) unauthorized.current();
        if(failure instanceof ApiError && failure.status===409) await refresh();
        throw failure;
      }
    });
    queue.current=update.catch(()=>{});
    return update;
  },[apply,refresh]);

  return { state,busy,error,commit,refresh,remove };
}
