import type { GroupIndex } from "./types";

const hash=/^[a-f0-9]{64}$/;
export const snapshotRecord=(index:GroupIndex,id:string)=>index.snapshots.find(s=>s.snapshotId===id||s.aliases?.includes(id));
export function validateIndex(data:unknown):asserts data is GroupIndex {
 const index=data as GroupIndex;
 if(index?.schemaVersion!==1||!Array.isArray(index.snapshots)||!Array.isArray(index.modSearchIndex)||!hash.test(index.currentSnapshotId)) throw new Error("组内 MOD 索引格式不受支持。");
 if(!index.snapshots.some(s=>s.snapshotId===index.currentSnapshotId&&!s.withdrawn)) throw new Error("当前快照未列入有效索引。");
 if(new Set(index.snapshots.map(s=>s.snapshotId)).size!==index.snapshots.length) throw new Error("快照索引含重复身份。");
 const identities=new Set(index.snapshots.map(s=>s.snapshotId));
 for(const s of index.snapshots) {
  if(!hash.test(s.snapshotId)||(!s.withdrawn&&(s.bundlePath!=="versions/"+s.snapshotId+"/bundle.json"||!hash.test(s.bundleSha256||"")))) throw new Error("快照路径或版本不合法。");
  if(s.aliases!==undefined&&!Array.isArray(s.aliases)) throw new Error("快照别名格式不合法。");
  for(const alias of s.aliases||[]){
   if(typeof alias!=="string"||!hash.test(alias)||identities.has(alias)) throw new Error("快照别名不合法或重复。");
   identities.add(alias);
  }
 }
}
