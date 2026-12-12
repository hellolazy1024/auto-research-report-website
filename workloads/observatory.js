// Original Workload Observatory renderer, adapted for a Workbench build.
export function renderObservatory(g, catalog) {

const $=id=>document.getElementById(id);
const nodes=new Map(g.nodes.map(x=>[x.id,x])), rules=new Map(g.relations.map(x=>[x.id,x]));
const names={C:'负载条件',B:'实际执行',P:'时间与资源',Z:'运行配置'};
const colors={C:'#2669bd',B:'#21805b',P:'#ac5b1b',Z:'#6651a4'};
const groupList=[...g.acquisition_groups,{id:'analysis-extension',title:'来源专用指标与联合分析投影',nodes:g.nodes.filter(n=>n.analysis_extension).map(n=>n.id),background:'核对来源、计量边界与身份后接入，不新增采集点'},{id:'Z-context',title:'额外运行上下文',nodes:g.nodes.filter(n=>n.groups.includes('Z-context')).map(n=>n.id),background:'配置来源与生效证据'}];
const groups=new Map(groupList.map(x=>[x.id,x]));
let current='decode_ns';
let activeBatch;
let userSelectedNode=false;
let graphNodeScope='focus';
let cardPosition;
let cancelCardDrag;
let associationMode='within';
let withinRole='P',withinPairId,withinSeed,withinScope='neighborhood',withinPopulation='execution',candidateRanking='representative';
const expandedStages=new Set(['input','queue','prefill','kv','decode','output','throughout','entry','engine','runtime','shared','config']);
let renderActiveNetworks;
const stageLabels={input:'1 输入与准备',queue:'2 接收与调度',prefill:'3 Prefill',kv:'4 KV / P-D 交接',decode:'5 Decode',output:'6 输出与结束',throughout:'贯穿 / 通信与计算重叠',entry:'请求入口与输出',engine:'推理引擎与 worker',runtime:'Agent runtime / 工具',shared:'主机 / 设备 / 通信',config:'Z 运行设置'};

const metricNames={
 decode_ns:'生成阶段经过时间',decode_tokens:'生成阶段实际处理的 token 数',
 prefill_ns:'处理输入阶段的经过时间',prefill_tokens:'处理输入时实际计算的 token 数',
 input_tokens:'接口记录的输入 token 数',input_tokens_local:'本地分词器数出的输入 token 数',
 output_tokens:'实际返回的输出 token 数',queue_ns:'首次排队时间',
 known_batch_member_count:'已核对到的同批请求数',num_preemptions:'请求被抢占的次数',
 communication_transit_ms:'通信实际传输阶段的耗时',communication_wait_ms:'通信等待时间',
 engine_requests_running:'引擎当前正在执行的请求数',engine_requests_waiting:'引擎当前等待的请求数',
 kv_cache_usage_pct:'对应 KV 池的使用比例',engine_kv_cache_usage_pct:'引擎共享 KV 池使用比例',
 cache_read_tokens:'接口报告从缓存读取的输入 token 数',kv_cache_bytes:'请求逻辑引用的 KV 字节数',
 engine_prefix_cache_queries_total:'本窗口本地前缀查询 token 数',
 engine_prefix_cache_hits_total:'本窗口本地前缀命中 token 数',
 engine_external_prefix_cache_queries_total:'本窗口外部前缀查询 token 数',
 engine_external_prefix_cache_hits_total:'本窗口外部前缀命中 token 数',
 engine_cached_prompt_tokens_by_source_total:'本窗口按缓存层记录的复用 token 数',
 engine_prefix_cache_hit_pct:'本窗口本地前缀命中率',
 engine_external_prefix_cache_hit_pct:'本窗口外部前缀命中率',
 local_prefix_admitted_tokens:'一次调度接纳的本地前缀 token 数',
 scheduler_candidate_token_budget:'调度检查时剩余的 token 预算',
 native_local_prefix_lookup_tokens:'本地前缀查询返回的 token 数',
 native_local_prefix_lookup_unadmitted_tokens:'查到但未采用的本地前缀 token 数',
 native_preemption_reprocessed_tokens:'抢占后确认重复处理的 token 数',
 engine_kv_offload_load_bytes_total:'本窗口 KV 回读字节数',
 engine_kv_offload_store_bytes_total:'本窗口 KV 写出字节数',
 engine_kv_offload_load_time_sum_ns:'本窗口 KV 回读调用耗时之和',
 engine_kv_offload_store_time_sum_ns:'本窗口 KV 写出调用耗时之和',
 engine_kv_offload_lookup_async_window_mean_ns:'本窗口异步查找平均耗时',
 engine_kv_offload_allocation_failures_total:'本窗口 KV 卸载分配失败次数',
 engine_kv_fetch_requests_by_stage:'采样时各阶段等待 KV 的请求数',
 engine_simple_kv_offload_load_blocks_total:'本窗口回读的 KV 块数',
 engine_simple_kv_offload_save_outcomes_total:'本窗口按结果记录的 KV 写出次数',
 engine_simple_kv_offload_pending_store_blocks:'采样时待写出的 KV 块数',
 engine_simple_kv_offload_used_blocks:'采样时卸载层已用的 KV 块数',
 engine_preemptions_total:'本窗口引擎抢占次数',
 engine_spec_decode_drafts_total:'本窗口生成草稿的轮次',
 engine_spec_decode_draft_tokens_total:'本窗口投机草稿 token 数',
 engine_spec_decode_accepted_tokens_total:'本窗口接受的投机 token 数',
 engine_spec_decode_accept_pct:'本窗口投机 token 接受率',
 native_spec_draft_tokens:'一次有效投机结果的草稿 token 数',
 native_spec_accepted_tokens:'一次有效投机结果的接受 token 数',
 pd_receive_completion_task_count:'本次等待已关联的完成门槛任务数',
 ttft_ns:'引擎入队到首个原生输出',
 token_interval_ns:'相邻原生输出 token 的间隔',
 first_semantic_delta_ns:'服务端 HTTP 入口到首个有效流式增量',
 semantic_delta_interval_ns:'服务端相邻有效流式增量的发送间隔',
 client_wall_ns:'客户端模型调用经过时间',
 request_token_interval_p95_ns:'单请求原生输出 token 间隔 P95',
 pd_ready_to_schedule_ns:'KV 就绪到下一次已观测调度的时间',
 pd_read_wall_ns:'一次 KV 读取接口从进入到返回的时间',
 kernel_duration_us:'单个设备操作的执行经过时间',
 kernel_wait_us:'原生导出记录的设备操作等待时间',
 kernel_name:'原生设备操作名称',kernel_type:'设备操作类型',
 kernel_input_shape:'设备操作输入张量形状',kernel_output_shape:'设备操作输出张量形状',
 computed_tokens:'已计算的 token 数',scheduled_tokens:'本步安排的 token 数',
 accepted_output_tokens:'接受的输出 token 数',native_output_tokens:'原生输出 token 数',
 native_sequence_tokens:'原生序列总 token 数',native_prompt_tokens:'原生输入 token 数',
 stale_output_count:'丢弃的过期输出数',reasoning_tokens:'推理输出 token 数',
};
const definitions={
 server_arrival_rate:'在同一入口统计每秒收到多少请求。使用服务端接收时点和选定窗口。',
 server_interarrival_ns:'同一入口两次相邻请求接收时点之间的间隔。',
 server_http_duration_ns:'服务端 HTTP 请求入口到响应结束的经过时间。',
 server_app_lifetime_ns:'服务端 ASGI 应用从进入到返回的经过时间，可能包含响应发送后的清理。',
 request_outcome:'请求是否正常完成、失败或中断。按来源记录的终态分类。',
 request_error_type:'来源记录的错误类型，用于区分失败类别。',
 request_finish_reason:'引擎或接口记录的生成结束原因，例如正常停止或长度上限。',
 native_running_requests:'调度器在该步骤记录的运行中请求数。',
 observed_execution_concurrency:'用有时间边界的执行记录计算实际重叠的请求数。',
 worker_execute_wall_ns:'worker 执行方法从进入到返回的经过时间，属于该次调用及其共享批次。',
 worker_sample_wall_ns:'worker 采样方法从进入到返回的经过时间，属于该次调用及其共享批次。',
 kv_block_reference_count:'请求在该快照中引用的 KV 条目数，按原生分组保留。',
 kv_group_page_size_bytes:'该 KV 分组一个逻辑页的字节数。',
 kv_group_reference_bytes:'该请求按分组统计的逻辑引用量。每组引用数乘该组页大小，再求和。',
 kv_pool_capacity_blocks:'该 KV 池可管理的总块数。',
 kv_pool_free_blocks_before:'同一 KV 池在该次事件发生前记录的空闲块数。',
 kv_pool_free_blocks_after:'同一 KV 池在该次事件发生后记录的空闲块数。',
 kv_pool_free_blocks_delta:'同一池同一事件的空闲块数变化，事件后减事件前。',
 kv_reclaimed_bytes:'该次回收释放的逻辑 KV 引用量。共享页和池实际释放须另查。',
 kv_reclaim_deferred:'本次请求的 KV 回收是否被推迟。',
 pd_local_block_count:'本次 P/D 交接任务记录的本地块数。',
 pd_remote_block_count:'本次 P/D 交接任务记录的远端块数。',
 pd_read_requested_bytes:'本次读取接口请求的字节数。',
 pd_transfer_outcome:'P/D 任务完成、失败或其他原生终态。',
 pd_kv_wait_ns:'引擎从进入 KV 等待到确认 KV 就绪的经过时间。传输与恢复调度另计。',
 process_hbm_bytes:'设备采样按进程报告的 HBM 占用。',
 device_hbm_bytes:'设备采样报告的整卡 HBM 占用。',
 cache_read_tokens:'模型接口报告的输入中从缓存复用的 token 数。引擎本地、外部前缀计数有各自的采集口径。',
 prefill_ns:'引擎记录的处理输入阶段经过时间。起止点按原生事件口径。',
 decode_ns:'引擎从首个到最后一个原生输出的经过时间，包含这段期间的等待。',
 token_interval_ns:'同一请求中两次相邻单 token 原生输出之间的经过时间。',
 request_token_interval_p95_ns:'在一个请求内部，对完整的相邻单 token 间隔取 P95。',
 engine_prefix_cache_hit_pct:'同一窗口内本地命中 token 增量除以本地查询 token 增量，再乘 100。',
 engine_external_prefix_cache_hit_pct:'同一窗口内外部命中 token 增量除以外部查询 token 增量，再乘 100。',
 engine_spec_decode_accept_pct:'同一窗口内接受的投机 token 增量除以草稿 token 增量，再乘 100。',
 engine_kv_offload_lookup_async_window_mean_ns:'累计异步查找耗时的窗口增量除以同系列查找次数的窗口增量。',
 kernel_op_state:'设备导出记录的操作状态，按 profiler 原始值解释。',
 kernel_accelerator_core:'设备导出记录的执行核心类型或标识。',
 kernel_block_count:'设备操作记录的执行块数。',
 kernel_mixed_block_count:'设备操作记录的混合执行块数。',
 kernel_input_dtype:'设备操作输入张量的数据类型。',
 kernel_output_dtype:'设备操作输出张量的数据类型。',
 kernel_input_format:'设备操作输入张量的原生布局格式。',
 kernel_output_format:'设备操作输出张量的原生布局格式。',
 communication_elapsed_ms:'一项原生通信操作的总经过时间，按 profiler 记录的起止点。',
 communication_sync_ms:'原生通信记录中的同步耗时。',
 communication_idle_ms:'原生通信记录中的空闲耗时。',
 communication_wait_ratio:'原生通信记录的等待占比，分母和单位沿用导出字段。',
 communication_sync_ratio:'原生通信记录的同步占比，分母和单位沿用导出字段。',
 communication_size_mb:'原生通信记录报告的消息规模。',
 communication_bandwidth_gbps:'原生通信记录报告的传输带宽。',
 communication_large_packet_ratio:'原生通信记录按导出定义划分的大包占比。',
 communication_size_distribution:'通信消息按原生大小区间分组后的分布。',
 device_step_compute_us:'Profiler 导出的设备迭代计算时间。',
 device_step_communication_us:'Profiler 导出的设备迭代通信时间。',
 device_step_overlap_us:'同一设备迭代中，计算和通信重叠的时间。',
 device_step_exposed_communication_us:'设备迭代中未被计算覆盖的通信时间，按原生导出口径。',
 device_step_prepare_us:'Profiler 导出的设备迭代准备时间。',
 device_step_free_us:'Profiler 导出的设备迭代空闲时间。',
 device_step_stage_us:'Profiler 导出的设备迭代阶段时间。',
 device_step_bubble_us:'Profiler 导出的设备迭代流水线气泡时间。',
 device_step_exclude_receive_us:'Profiler 导出的设备迭代排除接收通信后的时间。',
 logical_allocation_lifetime_us:'已配对分配记录和逻辑释放记录之间的经过时间。',
 allocator_active_lifetime_us:'已配对分配记录和分配器实际释放记录之间的经过时间。',
 allocator_action:'原生分配器记录的事件类别。',
 allocator_action_bytes:'原生分配器事件附带的字节数。',
 aicore_theoretical_us:'原生记录估算的 AI Core 理论时间。',
 vector_theoretical_us:'原生记录估算的 Vector 理论时间。',
 aic_total_cycles:'原生 Cube 执行周期数。周期转时间须另有设备时钟。',
 aiv_total_cycles:'原生 Vector 执行周期数。周期转时间须另有设备时钟。',
 aic_icache_miss_rate:'原生 Cube 指令缓存未命中占比。',
 aiv_icache_miss_rate:'原生 Vector 指令缓存未命中占比。',
 agent_model_call_ns:'Agent harness 内模型调用从开始到返回的经过时间。',
 agent_tool_method_ns:'Agent harness 内原生工具方法从开始到返回的经过时间。',
 agent_environment_method_ns:'Agent harness 内环境方法从开始到返回的经过时间。',
 agent_retry_count:'Agent harness 记录的实际重试次数。',
 agent_error_type:'Agent harness 记录的原生错误类别。',
 context_role_bytes:'按消息角色分组记录的上下文字节数。',
 input_component_sizes:'输入各组成部分的规模，沿用对应来源的分组与单位。',
 tool_input_bytes:'传给工具的输入数据大小，按接入框架记录的边界。',
 tool_output_bytes:'工具返回的数据大小，按接入框架记录的边界。',
 tool_transfer_bytes:'工具交互实际记录的传输字节数。',
 agent_cleanup_count:'Agent harness 记录的清理操作次数。',
 agent_reclaimed_bytes:'清理操作记录的逻辑回收量。',
 agent_executor_submit_ns:'向 Agent 执行器提交任务的调用经过时间。',
 agent_executor_queue_ns:'Agent 任务提交后等待执行器开始处理的时间。',
 agent_serialize_ns:'Agent 框架把对象编码成可传输表示的经过时间。',
 agent_deserialize_ns:'Agent 框架把编码载荷还原为对象的经过时间。',
 agent_ipc_send_ns:'Agent 跨进程发送操作经过时间。',
 agent_ipc_receive_ns:'Agent 跨进程接收操作经过时间。',
};
for(const side of ['host','device'])for(const scope of ['self','total'])for(const core of ['', '_aicore']){
  const name='operator_'+side+'_'+scope+core+'_us';
  definitions[name]='框架 profiler 记录的'+(side==='host'?'主机侧':'设备侧')+'算子耗时'+(scope==='self'?'（算子自身）':'（包含子调用的总时间）')+(core?'，限原生导出的 AI Core 项。':'。');
}
const operatorStats={call_count:'调用次数',total_us:'耗时总和',avg_us:'平均耗时',min_us:'最短耗时',max_us:'最长耗时',time_ratio:'耗时占比',time_variance:'耗时方差'};
for(const [id,label] of Object.entries(operatorStats))definitions['operator_'+id]='Profiler 对同组 API 或算子统计的'+label+'。统计分组沿用导出记录。';
const poolLabels={allocated:'已分配',reserved:'已预留',active:'活跃'};
for(const [state,label] of Object.entries(poolLabels)){
  definitions['profiler_pool_'+state+'_mb']='内存池在采样时的'+label+'空间。';
  for(const [phase,when] of Object.entries({allocation:'分配时',release:'释放时'}))
    definitions['pool_'+state+'_at_'+phase+'_mb']='记录'+when+'整个内存池的'+label+'空间。';
}
for(const [core,stages] of Object.entries({cube:['mac','scalar','mte1','mte2','fixpipe'],vector:['vec','scalar','mte2','mte3']}))
  for(const stage of stages){
    const label=core==='cube'?'Cube':'Vector';
    definitions[core+'_'+stage+'_time_us']='设备 profiler 记录的 '+label+' '+stage+' 流水段耗时。';
    definitions[core+'_'+stage+'_ratio']='设备 profiler 记录的 '+label+' '+stage+' 流水段占比，沿用原生分母。';
  }
const duplicateMeanings=new Map();
for(const node of g.nodes)duplicateMeanings.set(node.meaning,(duplicateMeanings.get(node.meaning)||0)+1);
function metricLabel(n){
  return metricNames[n.id]||(duplicateMeanings.get(n.meaning)>1
    ?definitions[n.id]?.split('。',1)[0]||n.meaning+' · '+n.id:n.meaning);
}
function metricDefinition(n){
  return definitions[n.id]||(duplicateMeanings.get(n.meaning)>1&&metricNames[n.id]?metricNames[n.id]:n.meaning);
}
function reading(value){return value==null?'缺测':typeof value==='object'?JSON.stringify(value):String(value)}
function tick(value){return value!==0&&(Math.abs(value)<.01||Math.abs(value)>=1e6)?value.toExponential(2):Number(value.toFixed(2)).toString()}
function relationLabel(r){return {calculation_or_consistency:'能按公式算',execution_identity_or_aligned_population:'属于同一次执行或同一可比群体',configuration_or_background:'用来区分运行条件',mechanism_or_statistical_hypothesis:'可能一起变化，待验证'}[r.connection_type]||'待核对的联系'}
const navigation=[...document.querySelectorAll('.sidebar nav a')];
function insertReportNav(sectionId,label,index){
  const nav=document.querySelector('.sidebar nav'),link=document.createElement('a');
  link.href='#'+sectionId;
  link.textContent=label;
  nav.insertBefore(link,nav.children[index]);
  navigation.splice(index,0,link);
}
window.addEventListener('scroll',()=>{
  let selected=navigation[0];for(const link of navigation){const section=document.querySelector(link.getAttribute('href'));if(section&&section.getBoundingClientRect().top<=110)selected=link;}
  for(const link of navigation)link.classList.toggle('active',link===selected);
},{passive:true});

const websiteReady = true;
if(g.website?.saved_definition?.definition_id){
  const note=add($('data-import'),'p','当前显示新版基础图，读数沿用这份历史分析。新增节点如无记录则留空。');
  note.className='small-copy';
}
function captureLabel(item){const source=item.source_labels||{},parts=[source.dataset_name||source.dataset_id||(source.covered_dataset_ids?.length?source.workload_ids[0]+' 整类':'未标注数据集'),source.origin_label, item.analysis_method==='cbpz-v1'?'标准全周期分析':item.analysis_method];if(item.analysis_parameters?.window_seconds)parts.push(item.analysis_parameters.window_seconds+'秒窗口');if(item.result_updated_at)parts.push((item.record_time_label||'记录更新')+' '+new Date(item.result_updated_at).toLocaleString('zh-CN'));return parts.filter(Boolean).join(' · ')}
const shownRecord=g.website?.capture_metadata;
const shownSource=shownRecord?.source_labels;
$('website-status').textContent=shownRecord?.id?(shownSource?.dataset_name||shownSource?.dataset_id||
  (g.rule_journal_analysis?.origin==='fixture'?'软件夹具 · 客户端流式输出':shownSource?.origin_label||'未标注负载')):
  g.offline_capture_label?'离线快照 · '+g.offline_capture_label:'离线基础图 · 未附采集数据';
if(shownRecord?.id){
  const run=$('active-run');run.textContent='结果批次 '+shownRecord.id+(shownRecord.result_updated_at?' · 更新 '+new Date(shownRecord.result_updated_at).toLocaleString('zh-CN'):'');
}
$('data-selectors').hidden=!websiteReady;
$('source-controls').hidden=!websiteReady;
$('source-controls').open=websiteReady&&!shownRecord?.id;

function openAnalysisTools(kind){const titles={lookup:'指标与关系查询',audit:'数据与采集详情'};for(const key of ['lookup','audit'])$(key+'-tools').hidden=key!==kind;$('analysis-tools-title').textContent=titles[kind];if(kind==='lookup'){renderList();draw();}$('analysis-tools').showModal()}
$('metric-query-button').onclick=()=>openAnalysisTools('lookup');$('data-audit-button').onclick=()=>openAnalysisTools('audit');$('close-analysis-tools').onclick=()=>$('analysis-tools').close();

$('refresh-captures').disabled=!websiteReady;
function downloadJSON(value,name){
  const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
$('save-analysis').onclick=()=>{
  const saved=g.website?.saved_definition,result={...g,...saved?.original};
  if(Object.keys(saved?.removed_view_fields||{}).length){
    result.batch_analysis={...result.batch_analysis,views:result.batch_analysis.views.map((view,i)=>{
      const restored={...view};
      for(const [field,rows] of Object.entries(saved.removed_view_fields[i]||{}))
        restored[field]={...view[field],...rows};
      return restored;
    })};
  }
  for(const key of saved?.absent||[])delete result[key];
  delete result.website;
  downloadJSON(result,'cbpz-analysis-result.json');
};
if(g.capture_ingestion){
  $('capture-readout').hidden=false;const details=$('capture-readout-content'),record=g.capture_ingestion;
  const resourceText=typeof record.resource_populations==='number'?record.resource_populations+' 个共享资源实体':record.resource_populations||'共享资源实体数量未确认';
  add(details,'p','当前采集包含 '+record.request_count+' 次模型/服务调用；'+resourceText+'；已进入分析的读数种类为 '+record.mapped_metrics.length+'。');
  if(record.field_coverage?.length){
    const coverage=add(details,'details','');
    add(coverage,'summary','81 项字段覆盖：'+record.required_fields_available+'/'+record.required_fields_total+' 项有有效读数');
    add(coverage,'p','数值按原始范围导入；共享观测去重后数量可能减少。未采到的值保持空缺。原始字段别名映射到其实际计量边界，不表示每个请求都有全部指标。');
    const table=add(coverage,'table',''),head=add(table,'tr','');
    for(const label of ['编号','原始字段','网站指标','源有效值','源空值','导入有效值','状态'])add(head,'th',label);
    for(const item of record.field_coverage){const row=add(table,'tr','');for(const value of [item.number,item.field,item.website_metrics.join(' / '),item.source_numeric,item.source_null,item.imported_numeric,item.state==='available'?'已导入':'未采到有效值'])add(row,'td',String(value));}
    add(coverage,'p','客户端归一化尝试：'+record.normalized_attempt_count+'；原生请求身份：'+record.native_request_count+'；资源样本：'+record.resource_sample_count+'。额外尝试和共享资源分开显示。');
  }
  if(record.missing_reasons?.length){
    const missing=add(details,'details','');add(missing,'summary','空值原因与原始覆盖范围');
    add(missing,'p','以下计数来自纳入的原始标准记录；不把空值补零，不把不同范围的计数相加当请求数。');
    const table=add(missing,'table','');const head=add(table,'tr','');
    for(const label of ['字段','计量范围','记录数','原始缺失原因'])add(head,'th',label);
    for(const item of record.missing_reasons){const row=add(table,'tr','');for(const value of [item.field,item.scope,item.count,item.reason])add(row,'td',String(value));}
  }
  if(record.identity_audit){
    const identity=add(details,'details','');add(identity,'summary','身份核验与去重结果');
    add(identity,'pre',JSON.stringify({identity:record.identity_audit,duplicates_removed:record.duplicate_records_removed,reference_gaps:record.reference_gaps},null,2));
    add(identity,'p','仅连接已核验的同一请求或资源。共享worker成员关系不代表逐请求独占成本；无法核验的记录保留在独立范围。');
  }
  if(record.limitations?.length)for(const note of record.limitations)add(details,'p',note);

}
const selectorCatalog=g.website?.display_catalog;
const selectedSource=g.website?.source_labels||{},viewSelection=g.website?.view_selection;
let filterKind=viewSelection?.kind||selectedSource.source_kind||'offline';
let filterWorkload=viewSelection?.workload||(selectedSource.workload_ids?.length===1?selectedSource.workload_ids[0]:'all');
let filterDataset=viewSelection?.dataset??selectedSource.dataset_id??'';
let filterRun=new URLSearchParams(location.search).has('capture')?(shownRecord?.id||''):'';
let captureRecords=[],datasetStatuses={},discoveryComplete=false;
function workloadClass(){return filterKind==='offline'&&selectorCatalog?.classes.find(c=>c.id===filterWorkload)}
function recordMatches(item){
  const source=item.source_labels||{};
  if(source.source_kind!==filterKind)return false;
  if(filterWorkload==='featured'&&!selectorCatalog.deliverables.some(d=>d.id===source.dataset_id))return false;
  if(workloadClass()&&!source.workload_ids?.includes(filterWorkload))return false;
  return filterDataset?source.dataset_id===filterDataset:!workloadClass()||!!source.covered_dataset_ids?.length;
}
let selectionDirty=false,selectionLoading=false;
function selectionNotice(message){
  const notice=$('selection-notice');notice.textContent=message;notice.hidden=!message;
}
function stageSelection(){
  selectionDirty=true;renderDataSelectors();
  selectionNotice(shownRecord?.id?'选择尚未应用。下方结论仍属于批次 '+shownRecord.id+'。':'选择尚未应用。');
}
$('apply-selection').onclick=()=>navigateSelection();
function navigateSelection(){
  if(selectionLoading)return;
  selectionLoading=true;$('apply-selection').disabled=true;$('apply-selection').textContent='正在应用…';
  selectionNotice(shownRecord?.id?'正在加载所选结果。当前仍显示批次 '+shownRecord.id+'。':'正在加载所选结果。');
  const query=new URLSearchParams({kind:filterKind,workload:filterWorkload,dataset:filterDataset});
  window.location.assign(filterRun?'?capture='+encodeURIComponent(filterRun):'?'+query);
}
function datasetChoices(){
  const known=new Map(),cls=workloadClass();
  const include=source=>filterKind==='offline'&&filterWorkload==='featured'?
    selectorCatalog.deliverables.some(d=>d.id===source.dataset_id):!cls||source.workload_ids?.includes(cls.id);
  if(filterKind==='offline'){
    for(const d of selectorCatalog.deliverables)if(filterWorkload==='all'||filterWorkload==='featured'||cls?.source_ids.includes(d.id))known.set(d.id,d.name);
    for(const row of selectorCatalog.classes)if(filterWorkload==='all'||cls?.id===row.id)for(const id of row.source_ids)if(!known.has(id))known.set(id,id==='HUMANEVAL'?'HumanEval':id);
  }
  const sources=captureRecords.filter(row=>row.state==='ready'&&row.source_labels?.source_kind===filterKind&&include(row.source_labels));
  for(const row of sources){const labels=row.source_labels;if(labels.dataset_id)known.set(labels.dataset_id,labels.dataset_name||known.get(labels.dataset_id)||labels.dataset_id);}
  return [...known].map(([id,name])=>({id,name,ready:captureRecords.some(r=>r.state==='ready'&&r.source_labels?.source_kind===filterKind&&r.source_labels.dataset_id===id)}));
}
function datasetStatusLabel(id,ready){
  if(ready)return '可查看结果包';
  const status=filterKind==='offline'?datasetStatuses[id]:null;
  return ({ready:'可查看结果包',reading:'结果目录读取中',error:'结果包读取失败',report_only:'报告已提交 · 未提交结果包',not_submitted:'未接入结果包'})[status?.state]||(!discoveryComplete?'结果目录读取中':'未接入结果包');
}
function renderDataSelectors(){
  if(!websiteReady||!selectorCatalog){$('data-selectors').hidden=true;return}
  $('source-kind').value=filterKind;
  const classSelect=$('workload-choice');classSelect.replaceChildren();
  for(const row of [{id:'all',name:'全部类别'},{id:'featured',name:'五个交付数据集'},...selectorCatalog.classes])add(classSelect,'option',row.id.startsWith('W')?row.id+' '+row.name:row.name).value=row.id;
  classSelect.value=filterWorkload;classSelect.closest('label').hidden=filterKind!=='offline';
  const datasets=$('dataset-choice');datasets.replaceChildren();
  const choices=datasetChoices(),cls=workloadClass(),available=captureRecords.filter(r=>r.state==='ready'&&recordMatches(r));
  add(datasets,'option',cls?'整类 '+cls.id:'全部来源').value='';
  for(const d of choices)add(datasets,'option',d.name+' · '+datasetStatusLabel(d.id,d.ready)).value=d.id;
  if(![...datasets.options].some(o=>o.value===filterDataset))add(datasets,'option',filterDataset||'全部来源').value=filterDataset;
  datasets.value=filterDataset;
  const runs=$('run-choice');runs.replaceChildren();
  add(runs,'option','最新可用结果').value='';
  for(const record of available)add(runs,'option',(record.result_updated_at?new Date(record.result_updated_at).toLocaleString('zh-CN')+' · ':'')+record.id).value=record.id;
  if(filterRun&&!available.some(r=>r.id===filterRun))add(runs,'option','固定结果 · '+filterRun).value=filterRun;
  runs.value=filterRun;
  const coverage=$('workload-coverage');coverage.replaceChildren();coverage.hidden=!cls;
  if(cls){
    const covered=new Set(selectedSource.covered_dataset_ids||[]);
    add(coverage,'p',cls.id+' '+cls.name+' · 目录中 '+cls.source_ids.length+' 个数据来源'+(covered.size?' · 本整类结果声明纳入 '+covered.size+' 个来源':''));
    for(const d of choices){
      const button=add(coverage,'button',d.name+(covered.has(d.id)?' · 已纳入整类':' · '+datasetStatusLabel(d.id,d.ready)));
      button.onclick=()=>{filterDataset=d.id;filterRun='';stageSelection()};
    }
  }
  $('selection-state').textContent=cls&&!filterDataset?
    (available.length?'整类视图仅使用明确标注来源覆盖的联合结果。':'暂无整类联合分析。可查看已接入的单来源结果。'):
    available.length?'当前范围有 '+available.length+' 份分析记录。下方子图和统计来自所选结果。':'当前选择暂无分析结果。';
  if(!available.length&&filterDataset){
    const status=filterKind==='offline'?datasetStatuses[filterDataset]:null;
    $('selection-state').textContent=status?.state==='report_only'?'该数据集已提交报告，但PR没有提交结果包；当前网站无法绘制该批原始分析图。':status?.state==='reading'?'正在读取结果目录，尚未完成检查。':status?.state==='ready'?'该数据集有可查看结果包，但当前workload类别没有声明覆盖；可在“五个交付数据集”中查看。':status?.state==='error'?'结果包读取失败，请查看数据详情中的错误。':'当前没有接入该数据集的结果包。';
    if(status?.state==='report_only'&&status.report_pr){const link=add($('selection-state'),'a',' 查看PR #'+status.report_pr);link.href='https://github.com/intellistream/llm-workload-mod-evidence/pull/'+status.report_pr;link.target='_blank';link.rel='noreferrer'}
  }
  if(selectionDirty)$('selection-state').textContent='应用选择后加载对应批次。';
  if(!g.website.capture_id&&viewSelection)$('website-status').textContent='当前选择尚无可用结果';
}
$('source-kind').onchange=()=>{filterKind=$('source-kind').value;filterWorkload='all';filterDataset='';filterRun='';stageSelection()};
$('workload-choice').onchange=()=>{filterWorkload=$('workload-choice').value;filterDataset='';filterRun='';stageSelection()};
$('dataset-choice').onchange=()=>{filterDataset=$('dataset-choice').value;filterRun='';stageSelection()};
$('run-choice').onchange=()=>{filterRun=$('run-choice').value;stageSelection()};
const isCharacterization=(!!g.website||g.analysis_preview_source==='offline')&&filterKind==='offline';
$('candidate-stage-guide').textContent=isCharacterization?
  '先沿基础图查看本批有证据的跨类联系和观测差异，再分析各类内部的因素组合。':
  '从合格历史偏离、时段变化或已登记对照中的指标变化出发，沿基础图追查执行证据。';
if(isCharacterization){
  $('supplementary-title').textContent='图表证据：分布与独立指标';
}
async function refreshCaptures(){
  try{

    captureRecords=catalog.captures;datasetStatuses=catalog.dataset_statuses||{};discoveryComplete=catalog.discovery_complete!==false;renderDataSelectors();const select=$('capture-select');select.replaceChildren();
    const matching=captureRecords.filter(recordMatches);
    for(const item of matching){const option=add(select,'option',captureLabel(item)+' · '+({ready:'已分析',pending:'采集中',error:'读取失败'}[item.state]||item.state));option.value=item.id;option.disabled=item.state!=='ready'}
    const active=g.website.capture_id,record=captureRecords.find(x=>x.id===active);if(active)select.value=active;
    $('import-status').textContent=matching.filter(x=>x.state!=='ready').map(x=>x.message||'等待完整观测文件').join('；')||(g.bundle_display?.notice||'当前结果读取完成。');
    if(!selectionDirty&&!selectionLoading){
      const newest=matching.filter(r=>r.state==='ready').sort((a,b)=>Number((b.name||'').endsWith('--native.cbpz.json.gz'))-Number((a.name||'').endsWith('--native.cbpz.json.gz'))||(b.result_updated_at||'').localeCompare(a.result_updated_at||'')||b.id.localeCompare(a.id))[0];
      const refreshed=record?.state==='ready'&&record.revision!=null&&record.revision!==g.website.capture_revision;
      const newer=newest&&newest.id!==active&&(!record||(newest.result_updated_at||'')>(record.result_updated_at||''));
      selectionNotice(refreshed||newer?'有可用的新结果。下方仍显示 '+(active?'已加载批次 '+active:'当前空视图')+'。在“切换负载或运行”中应用选择。':'');
    }
  }catch(error){$('import-status').textContent=error.message}
}
$('capture-select').onchange=()=>window.location.assign('?capture='+encodeURIComponent($('capture-select').value));
$('refresh-captures').onclick=refreshCaptures;
if(websiteReady) refreshCaptures();
window.addEventListener('pageshow',event=>{
  if(!event.persisted||!websiteReady)return;
  selectionLoading=false;$('apply-selection').disabled=false;$('apply-selection').textContent='应用选择';
  if(selectionDirty)stageSelection();refreshCaptures();
});

function add(root,tag,value){const el=document.createElement(tag);el.textContent=value;root.append(el);return el}
function choose(id){current=id;if($('analysis-tools').open)renderList();renderDetail();}
function placeCard(left,top){
  const card=$('node-card'),box=card.getBoundingClientRect();
  cardPosition={left:Math.max(8,Math.min(left,innerWidth-box.width-8)),top:Math.max(8,Math.min(top,innerHeight-box.height-8))};
  card.style.left=cardPosition.left+'px';card.style.top=cardPosition.top+'px';card.style.right='auto';
}
window.addEventListener('resize',()=>{if(cardPosition&&!$('node-card').hidden)placeCard(cardPosition.left,cardPosition.top)});
function enableCardDrag(handle){
  handle.onpointerdown=event=>{
    if(event.button!==0||event.target.closest('button'))return;
    cancelCardDrag?.();
    const box=$('node-card').getBoundingClientRect(),drag={id:event.pointerId,x:event.clientX,y:event.clientY,left:box.left,top:box.top},controller=new AbortController();
    cancelCardDrag=()=>{controller.abort();handle.classList.remove('dragging');cancelCardDrag=undefined};
    window.addEventListener('pointermove',move=>{if(move.pointerId===drag.id)placeCard(drag.left+move.clientX-drag.x,drag.top+move.clientY-drag.y)},{signal:controller.signal});
    const finish=up=>{if(up.pointerId===drag.id)cancelCardDrag?.()};
    window.addEventListener('pointerup',finish,{signal:controller.signal});window.addEventListener('pointercancel',finish,{signal:controller.signal});
    handle.classList.add('dragging');event.preventDefault();
  };
  handle.onkeydown=event=>{
    if(event.target!==handle||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return;
    const box=$('node-card').getBoundingClientRect(),step=event.shiftKey?36:12;
    placeCard(box.left+(event.key==='ArrowRight'?step:event.key==='ArrowLeft'?-step:0),box.top+(event.key==='ArrowDown'?step:event.key==='ArrowUp'?-step:0));event.preventDefault();
  };
}
function openNodeCard(id){
  cancelCardDrag?.();
  userSelectedNode=true;choose(id);renderActiveNetworks?.();
  const n=nodes.get(id),card=$('node-card'),item=activeBatch?.metrics[id];
  card.replaceChildren();card.hidden=false;card.style.setProperty('--card-color',colors[n.role]);
  const handle=add(card,'div','');handle.className='card-drag-handle';handle.tabIndex=0;handle.setAttribute('aria-label','拖动指标卡片，也可使用方向键移动');handle.title='按住标题栏拖动，也可用方向键移动';add(handle,'span','⠿  指标详情 · 拖动可移动');enableCardDrag(handle);
  const close=add(handle,'button','×');close.className='close';close.setAttribute('aria-label','关闭指标卡片');close.onclick=()=>{cancelCardDrag?.();card.hidden=true;userSelectedNode=false;renderActiveNetworks?.()};
  add(card,'p',n.role+' · '+names[n.role]).style.color=colors[n.role];
  add(card,'h2',metricLabel(n));
  const meta=add(card,'div','');meta.className='metric-meta';add(meta,'code',n.id);
  add(meta,'span',' · '+(n.display_stage==='throughout'&&!n.display_lifecycle_bridge?stageLabels[n.display_layer]:(stageLabels[n.display_stage]||names[n.role])));
  const definition=metricDefinition(n);
  if(definition.replace(/。$/,'')!==metricLabel(n))add(card,'p',definition).className='metric-definition';
  renderReadout(card,n,item);
  if(item&&!isCharacterization){
    const history=add(card,'details','');add(history,'summary','历史参考与偏离');
    add(history,'p',item.reference_blocks>=40?'已有参考块 '+item.reference_blocks:'参考不足：当前合格参考块 '+item.reference_blocks);
    add(history,'p','参考块是经审查且可比较的历史时段或批次，不是当前请求数；门槛是值得关注的最小差值，历史范围是这些参考块统计量的P05—P95。');
    if(item.reference_low!==undefined){
      add(history,'p','历史通常范围：'+tick(item.reference_low)+'—'+tick(item.reference_high)+' '+(n.unit||''));
      add(history,'p','历史中位数 '+tick(item.reference_median)+'；本批差值 '+(item.delta==null?'缺测':tick(item.delta))+'；关注差值门槛 '+reading(item.min_effect)+' '+(n.unit||''));
    }
    if(item.reference_distribution)add(history,'p','历史类别分布：'+reading(item.reference_distribution)+'；本批分布差异 '+(item.distribution_distance==null?'缺测':tick(item.distribution_distance)));
    const stateNames={reference_insufficient:'参考不足，暂不判断异常',within_screen:'未超过当前筛查门槛',deviation_candidate:'超过筛查门槛，待核查',missing:'本批缺测',insufficient_samples:'本批有效样本不足',effect_threshold_unspecified:'尚未设置关注差值门槛'};
    add(history,'p','判断：'+(stateNames[item.status]||item.status));
  }
  const coverage=g.capture_ingestion?.raw_field_coverage?.[n.id];
  if(coverage?.recorded)add(card,'p','原件 '+coverage.recorded+' 条 · 已用 '+(coverage.used||0)+
    ' · 空值 '+(coverage.null||0)+' · 关联未通过 '+(coverage.native_join_rejected||0)+
    ' · 已记录未映射 '+(coverage.present_not_projected||0));
  const rawExamples=g.capture_ingestion?.unmapped_metric_examples?.[n.id]||[];
  if(rawExamples.length){
    const raw=add(card,'details','');add(raw,'summary','已记录未纳入分析的原始读数');
    for(const item of rawExamples)add(raw,'p',reading(item.value)+(item.unit?' '+item.unit:'')+' · '+(item.scope||'原始范围未标明')+' · '+item.evidence_id);
  }
  const otherViews=(g.batch_analysis?.views||[]).filter(view=>view.id!==activeBatch?.id&&view.metrics[n.id]?.observed>0);
  if(otherViews.length){
    const scopes=add(card,'details','');add(scopes,'summary','其他统计范围有读数 · '+otherViews.length);
    for(const view of otherViews){
      const entry=add(scopes,'button',view.label+' · '+view.metrics[n.id].observed+' 条');
      entry.onclick=()=>{$('batch-unit').value=view.id;drawWhole(false);openNodeCard(id)};
    }
  }
  const availability={pending_harness_adapter:'待接具体 Agent 框架',source_dependent:'取决于原生来源及本次采集是否开启',requires_run_configuration_evidence:'需提供该次运行配置证据',requires_initialization_evidence:'需核对组件初始化或实际生效证据'};
  const origin=add(card,'details','');add(origin,'summary','原理、采集来源与原始字段');
  add(origin,'p','原始单位 '+(n.unit??'按来源原生口径')+' · '+(availability[n.availability]||'依来源而定'));
  renderSources(origin,n);
  const audit=g.metric_connection_audit?.find(row=>row.metric===id);
  if(audit){const reviewed=add(origin,'details','');add(reviewed,'summary','逐指标连边审查');add(reviewed,'pre',JSON.stringify(audit,null,2));}
  add(card,'h3','从这个指标继续查');
  if(activeBatch&&g.within_class_analysis&&n.role!=='Z'){const analyze=add(card,'button','查看同类指标的关联矩阵');analyze.onclick=()=>{withinRole=n.role;withinPairId=undefined;drawWhole(false);$('within-analysis').scrollIntoView({block:'start',behavior:'smooth'})};}
  const relationPanel=add(card,'section','');relationPanel.className='node-relation-panel';
  const list=add(card,'div','');list.className='rule-list';
  if(!n.relations.length)add(list,'p','这个指标目前用于看分布或分组差异，基础图暂无已登记关系。');
  for(const key of n.relations){
    const r=rules.get(key),entry=add(list,'div','');
    const button=add(entry,'button',relationHelp(r).title);button.className='rule-title';
    const help=relationHelp(r);add(entry,'p',relationLabel(r)+' · '+help.what);
    button.onclick=()=>{chooseRelation(r,id);renderRelationCard(relationPanel,r,id);relationPanel.scrollIntoView({block:'nearest'});};
    const peers=r.metrics.filter(peer=>peer!==id).map(peer=>nodes.get(peer));
    for(const peer of peers)nodeJump(entry,peer,'查看 ');
  }
  const statistical=(activeBatch?associationReport(activeBatch)?.pairs:[])||[];
  const pairs=statistical.filter(p=>p.candidate&&[p.left,p.right].includes(id)&&![p.left_role,p.right_role].includes('Z'));
  if(pairs.length){
    const details=add(card,'details','');add(details,'summary','本批一起变化的指标 · '+pairs.length+' 项');
    add(details,'p','用已配对的样本比较两项指标的排名。ρ 的正负表示同向或反向变化。');
    for(const pair of pairs){
      const peer=nodes.get(pair.left===id?pair.right:pair.left);
      if(!peer)continue;
      const line=add(details,'div','');nodeJump(line,peer);
      const evidence=add(line,'button','看配对 · ρ '+tick(pair.rho)+' · '+pair.n+' 组');
      evidence.onclick=()=>{card.hidden=true;userSelectedNode=false;selectAssociation(pair)};
    }
  }
  if(cardPosition)placeCard(cardPosition.left,cardPosition.top);
}
function nodeJump(root,node,prefix='',onClick=()=>focusNode(node.id)){
  const b=add(root,'button',prefix+metricLabel(node));b.title=node.id;b.onclick=onClick;return b;
}
function focusNode(id){
  const node=nodes.get(id),stage=node.display_stage;
  if(stage)expandedStages.add(stage);
  if(node.display_layer)expandedStages.add(node.display_layer);
  openNodeCard(id);
  document.querySelector('[data-network-node="'+CSS.escape(id)+'"]')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
function renderWindowReadings(root,node){
  const windows=g.profiler_window_analysis?.windows||[],items=windows.filter(w=>w.metrics[node.id]&&(!activeBatch?.source_id||w.source_counts[activeBatch.source_id]));
  if(!items.length)return;
  const details=add(root,'details','');add(details,'summary','与请求执行对齐的采样窗口 · '+items.length+' 组');
  const table=inspectionTable(details,['窗口 / rank','当前读数','汇总方式','涉及请求']);
  for(const window of items){const item=window.metrics[node.id],row=add(table,'tr','');
    add(row,'td',window.window_id+' / '+window.rank);add(row,'td',displayReading(node,item));
    add(row,'td',item.method);add(row,'td',String(window.request_count));
  }
}
function renderProfileWindowPanel(target){
  let root=$('profile-window-joint');if(!root){root=document.createElement('section');root.id='profile-window-joint';root.className='panel';$('whole-cross').closest('.svg-scroll').after(root)}root.replaceChildren();
  const report=g.profiler_window_analysis,captures=g.profiler_capture_analysis;root.hidden=!report&&!captures;
  if(!report){if(!captures)return;add(root,'h3','周期 Profiler 采样覆盖');add(root,'p','已纳入 '+captures.captures+' 组采集片段×rank，图中蓝线显示片段内的设备观测。请求与片段的时间联合映射等待源端窗口和时钟元数据。');
    const button=add(root,'button','查看 Profiler 片段内部分析');button.onclick=()=>{withinPopulation='windows';withinPairId=undefined;drawWhole(false);$('within-analysis').scrollIntoView({block:'start'})};return;}

  add(root,'h3','请求与周期 Profiler 联合窗口');
  const windows=report.windows.filter(w=>!target.source_id||w.source_counts[target.source_id]);add(root,'p',new Set(windows.map(w=>w.window_id)).size+' 个实际时窗 · '+windows.length+' 组窗口×rank。请求侧保留全程记录；设备侧按下列有效采样区间联合分析。');
  for(const [source,coverage] of Object.entries(report.coverage_by_source||{})){if(target.source_id&&source!==target.source_id)continue;add(root,'p',source+'：'+coverage.profiled_requests+' / '+coverage.request_total+' 条请求进入Profiler窗口，'+coverage.time_windows+' 个时窗'+(coverage.profiled_requests?'':' · Profiler尚未覆盖，已采请求数据继续展示'));}
  add(root,'p',report.counting);
  const table=inspectionTable(root,['采样窗口 / rank','有效采集时长','涉及请求与来源','worker 调用','通信等待']);
  for(const window of windows){const row=add(table,'tr','');add(row,'td',window.window_id+' / rank '+window.rank);
    add(row,'td',tick((window.end_monotonic_ns-window.start_monotonic_ns)/1e9)+' 秒');
    add(row,'td',window.request_count+' 条 · '+Object.entries(window.source_counts).map(([k,v])=>k+' '+v).join(' / '));
    add(row,'td',String(window.worker_call_count));
    add(row,'td',window.metrics.communication_wait_ms?displayReading(nodes.get('communication_wait_ms'),window.metrics.communication_wait_ms):'该窗未提供');
  }
  const button=add(root,'button','查看窗口的类内与跨类分析');button.onclick=()=>{withinPopulation='windows';withinPairId=undefined;drawWhole(false);$('within-analysis').scrollIntoView({block:'start'})};
  const detail=add(root,'details','');add(detail,'summary','窗口端点、时钟依据与原件回查');add(detail,'pre',JSON.stringify({windows:report.windows.map(w=>({id:w.sample_id,clock_basis:w.clock_basis,clock_error_ns:w.clock_error_ns,source_sha256:w.source_sha256,request_ids:w.request_ids,worker_batch_ids:w.worker_batch_ids,partial_worker_call_count:w.partial_worker_call_count})),rejected:report.rejected_windows},null,2));
}
function renderReadout(root,node,item){
  renderWindowReadings(root,node);
  if(item?.scope_readings?.length){
    const box=add(root,'div','');box.className='metric-readout';
    add(box,'span','按实际观测范围查看');
    add(box,'strong',item.scope_readings.length+' 组有值记录');
    add(box,'span','逐范围保留计量值，点开查看对应窗口、rank、设备或进程。');
    const details=add(root,'details','');details.open=true;add(details,'summary','各范围的读数与证据');
    const table=inspectionTable(details,['观测范围','读数','有效记录数']);
    for(const scope of item.scope_readings){
      const row=add(table,'tr','');add(row,'td',scope.label);
      add(row,'td',displayReading(node,scope)+(scope.reducer?'（'+reducerLabel(scope.reducer)+'）':''));
      add(row,'td',String(scope.records??'未记录'));
      if(scope.category_counts?.length){
        const distribution=add(details,'details','');add(distribution,'summary',scope.label+' · 分类频率与耗时');
        const content=add(distribution,'div','');let limit=20;
        const show=()=>{content.replaceChildren();const table=inspectionTable(content,['类别','记录数','对应原生行耗时合计（μs）']);
          for(const category of scope.category_counts.slice(0,limit)){const row=add(table,'tr','');for(const value of [category.value,category.count,tick(category.row_duration_sum_us)])add(row,'td',String(value))}
          if(limit<scope.category_counts.length){const more=add(content,'button','再显示20类');more.onclick=()=>{limit+=20;show()}}
        };show();
      }
      const source=add(details,'details','');add(source,'summary',scope.label+' · 来源');add(source,'pre',JSON.stringify(scope.evidence,null,2));
    }
    return;
  }
  const box=add(root,'div','');box.className='metric-readout'+(item?.value==null?' missing':'');
  add(box,'span','当前范围 · '+(activeBatch?.label||'基础图'));
  add(box,'strong',item?.value==null?'暂无读数':displayReading(node,item));
  if(item?.total!=null)add(box,'span','有读数 '+item.observed+' / '+item.total+' 条'+(item.reducer?' · '+reducerLabel(item.reducer):''));
  if(item?.value==null)add(box,'span',item?(item.missing_reason||'分析记录中该值为空或没有合格样本。'):'当前范围未映射该指标。');
}
function renderSources(root,n){
  for(const id of n.groups){
    const group=groups.get(id);
    if(group)add(root,'p',group.title+' · '+id);
  }
  const paths=[...new Set(n.bindings.flatMap(b=>[b.field_path,b.evidence,b.source_symbol]).filter(Boolean))];
  if(paths.length)add(root,'p','原始字段或采集位置 '+paths.join(' / '));
  const sourceIds=new Set(n.bindings.flatMap(b=>[...(b.source_ids||[]),b.producer_origin_id].filter(Boolean)));
  renderGraphSources(root,sourceIds);
  const raw=add(root,'details','');add(raw,'summary','原始来源定义');add(raw,'pre',JSON.stringify(n.bindings,null,2));
}
function renderRelationCard(root,r,from,lookup=false){
  root.replaceChildren();root.classList.add('relation-card');
  const help=relationHelp(r);
  add(root,'h3',help.title);
  add(root,'p',relationLabel(r)).className='evidence-label';
  add(root,'p',help.what);
  if(r.expression){
    const details=add(root,'details','');details.open=r.connection_type==='calculation_or_consistency';
    add(details,'summary',details.open?'计算式或核对式':'统计或关联定义');add(details,'pre',r.expression).className='rule-formula';
  }
  const conditions=add(root,'details','');conditions.open=true;
  add(conditions,'summary','连边成立需要什么');
  const checks=add(conditions,'ul','');
  for(const condition of new Set([help.when,...r.conditions].filter(Boolean)))add(checks,'li',condition);
  if(r.support_operands?.length)add(conditions,'p','计算还要读这些原始字段 '+r.support_operands.join('、'));
  if(r.analysis_use)add(root,'p',r.analysis_use);
  const counted=activeBatch?.edge_coverage?.pairs[r.id]||[];
  const supported=counted.filter(pair=>pair.metrics.includes(from)&&(pair.request_support||pair.window_support||pair.capture_support));
  if(supported.length){add(root,'h4','这批数据怎样覆盖这条关系');for(const pair of supported){const labels=[];
    if(pair.request_support)labels.push(pair.request_support+'/'+pair.request_total+' 条请求');
    if(pair.window_support)labels.push(pair.window_support+'/'+pair.window_total+' 个联合采样窗口×rank');
    if(pair.capture_support)labels.push(pair.capture_support+'/'+pair.capture_total+' 个 Profiler 片段×rank');
    add(root,'p',pair.metrics.map(key=>metricLabel(nodes.get(key))).join(' ↔ ')+'：'+labels.join('；'));
  }}
  add(root,'h4','参与指标与本批读数');
  const table=inspectionTable(root,['指标','当前读数']);
  for(const id of r.metrics){
    const node=nodes.get(id),item=activeBatch?.metrics[id],row=add(table,'tr',''),cell=add(row,'td','');
    if(id===from)add(cell,'b',metricLabel(node)+'（当前）');
    else nodeJump(cell,node,'',lookup?()=>{choose(node.id);chooseRelation(r,id);}:undefined);
    add(add(row,'td',''),'strong',metricReading(node,item)).className='numeric';
  }
  renderRelationEvidence(root,r);
  const basis=add(root,'details','');add(basis,'summary','原理与来源');
  add(basis,'p',r.reasoning_basis?.interpretation||help.what);
  renderGraphSources(basis,r.source_ids||[]);
  for(const key of r.reasoning_basis?.principle_sources||[]){
    const source=g.reasoning_principles?.[key];
    if(!source)continue;
    const p=add(basis,'p',source.principle+' ');
    const link=add(p,'a','查看方法依据');link.href=source.url;link.target='_blank';link.rel='noreferrer';
  }
}
function renderGraphSources(root,ids){
  for(const id of ids){
    const source=g.producer_sources?.[id]||g.acquisition_source_references?.[id];
    if(!source)continue;
    const line=add(root,'p','');
    add(line,'code',[source.path,source.line,source.symbol].filter(Boolean).join(' · '));
    if(source.principle)add(line,'span',' · '+source.principle);
    if(source.scope)add(line,'span',' · '+source.scope);
  }
}
function inspectionTable(root,headers){
  const table=add(root,'table','');table.className='inspect-table';
  const head=add(add(table,'thead',''),'tr','');
  for(const title of headers)add(head,'th',title).scope='col';
  return add(table,'tbody','');
}
function renderRelationEvidence(root,r){
  const contract=g.cross_class_evidence?.[r.id]||g.same_class_evidence?.[r.id];
  if(activeBatch){
    add(root,'h4','本批证据');
    const audit=activeBatch.edge_coverage;
    if(audit){
      const counts=audit.pairs[r.id]||[];
      add(root,'p','计数口径：实际执行和计算核验按原始范围计；请求数按身份去重。共测值单列。');
      if(!counts.length)add(root,'p','本范围没有可计数的同范围配对。');
      for(const pair of counts){
        const scope=Object.entries(pair.scopes).map(([key,count])=>key+' '+count.supported+' 已核验 / '+count.coobserved+' 同范围共测').join('；');
        add(root,'p',pair.metrics.map(id=>metricLabel(nodes.get(id))).join(' ↔ ')+' · '+pair.request_support+'/'+pair.request_total+' 条请求支持 · '+pair.request_coobserved+' 条有共测。'+scope);
        if(pair.examples?.length){const refs=add(root,'details','');add(refs,'summary','原件样本与证据 ID');add(refs,'pre',JSON.stringify(pair.examples,null,2));}
      }
    }else add(root,'p','此结果缺少全量连边计数；用原件重新分析后可查看。');
    const observed=r.metrics.filter(id=>activeBatch.metrics[id]?.value!=null);
    add(root,'p','参与指标中 '+observed.length+' / '+r.metrics.length+' 项有读数。');
    const missing=r.metrics.filter(id=>!observed.includes(id));
    if(missing.length)add(root,'p','当前范围缺少读数：'+missing.map(id=>metricLabel(nodes.get(id))).join('、'));
    const pairs=activeBatch.verified_execution_pairs?.[r.id]||[];
    for(const pair of pairs)add(root,'p','已对上原件 '+pair.count+' 组 · '+pair.metrics.map(id=>metricLabel(nodes.get(id))).join(' ↔ '));
    const verified=activeBatch.relationship_checks?.[r.id];
    if(verified){
      const lead=verified.state==='verified_derivation'?'本范围通过核验':'本范围尚未通过核验';
      const counts=verified.incompatible_requests?
        '已拒绝 '+verified.incompatible_requests+' 条，尚待核对 '+verified.unchecked_candidates+' 条。':
        '有可核对读数的请求 '+verified.candidate_requests+' 条。';
      add(root,'p',lead+' '+verified.verified_requests+' / '+verified.request_count+' 条请求。'+
        counts+verified.basis+'。');
    }
    if(!verified&&!pairs.length)add(root,'p','本范围暂无这条关系的执行配对或计算核验。');
    const blocked=g.batch_analysis?.known_blocked_checks?.find(check=>check.relationship_id===r.id);
    if(!verified&&blocked?.state==='not_evaluated'){
      const reason=r.id==='native_latency'?'还需核对排队结束、首次调度和首输出的原始端点。':blocked.reason;
      add(root,'p','本批尚未核验这项计算。'+(reason||''));
    }
  }
  if(!contract)return;
  const detail=add(root,'details','');
  add(detail,'summary','原始证据、适用范围与拒连条件');
  if(contract.scope)add(detail,'p',contract.scope);
  for(const record of contract.required_records||[])add(detail,'p','• '+record);
  if(contract.falsifier)add(detail,'p','应拒连或复查的情形：'+contract.falsifier);
  for(const [id,entry] of Object.entries(contract.input_contracts)){
    const fields=entry.bindings.map(b=>b.field_path||b.fields||b.evidence||b.source_symbol).filter(Boolean);
    add(detail,'p',metricLabel(nodes.get(id))+' · '+(entry.unit??'按原生口径')+
      (fields.length?' · '+[...new Set(fields)].join(' / '):''));
  }
}
function button(root,n){const b=add(root,'button',metricLabel(n));b.title=n.id;b.className=n.id===current?'active':'';b.onclick=()=>choose(n.id);return b}
function renderList(){
  const list=$('lanes');list.replaceChildren();
  const q=$('query').value.trim().toLowerCase(), selected=$('group').value;
  const filtered=g.nodes.filter(n=>(!selected||n.groups.includes(selected))&&
    [n.id,metricLabel(n),metricDefinition(n),...n.groups.map(id=>id+' '+(groups.get(id)?.title||''))].join(' ').toLowerCase().includes(q));
  filtered.sort((a,b)=>Number(activeBatch?.metrics[b.id]?.value!=null)-Number(activeBatch?.metrics[a.id]?.value!=null));
  $('lookup-count').textContent=filtered.length+' 项指标 · 当前范围 '+filtered.filter(n=>activeBatch?.metrics[n.id]?.value!=null).length+' 项有读数';
  for(const n of filtered){
    const row=add(list,'tr',''),name=add(row,'td',''),item=activeBatch?.metrics[n.id];
    button(name,n);add(name,'small',n.role+' · '+n.id);
    add(row,'td',metricDefinition(n));
    const value=add(row,'td','');
    add(value,item?.value==null?'span':'strong',metricReading(n,item)).className='numeric';
    if(item?.total!=null)add(value,'small',item.observed+' / '+item.total+' 条有读数');
  }
}
function svg(tag,attributes,value){
  const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [k,v] of Object.entries(attributes))el.setAttribute(k,v);
  if(value)el.textContent=value;return el;
}
const friendly={
 review_output_to_client_effect:[
  '引擎变慢有没有传到服务端输出和客户端',
  '分别比较引擎原生输出间隔、服务端有效流式增量发送间隔，以及客户端整次调用耗时。客户端首块到达时间需另有接收记录。',
  '用传播令牌核对同一请求和 HTTP 尝试，并核对客户端起止口径。跨层比较绝对时点需要时钟对齐。流式增量可以合并多个 token。',
   ],

 phase_cost:['同样多的工作，花了多久','用阶段耗时除以该阶段实际处理的 token 数，比较单位工作经过时间。','工作量和耗时来自同一请求的同一阶段，工作量大于零。等待也算在经过时间内。'],
 native_latency:['首 token 前，时间花在哪','端点一致时，首次排队和 prefill 两段可以加成首 token 延迟。','首次入队、首次调度和首输出的端点能一一对齐。中途重新排队要另外核对。'],
 native_itl:['生成输出的间隔加起来有多久','把首输出到末输出之间的每个完整间隔相加，核对 decode 经过时间。','每个输出事件恰好一个 token，所有间隔都齐全，使用同一组时间戳。'],
 communication_decode:['通信变忙时，生成是否也变慢','比较同一批窗口里通信耗时、输出间隔和 decode 耗时是否一起变化。','先对齐设备、窗口和时钟，再比较工作量、batch 组成和运行设置。'],
 batch_pressure:['同批请求更多时，是否更慢','查看 batch 成员、抢占、实际工作量与 decode 时间的共同变化。','请求必须确实参加该 batch，成员数要区分已知成员和完整 batch；比较相近工作量。'],
 offloading_decode:['开启卸载后，生成有没有变化','对比确认开启和关闭卸载的运行，观察 decode 工作量和时间。','同材料和相近负载，并核对模型、硬件和其他机制。'],
 cache_mechanism_work:['缓存是否减少了实际工作','比较缓存生效状态、命中计数、实际 prefill 工作及其耗时。','接口返回的命中 token 和引擎实际少算的 token 要分别核对。'],
};
function relationHelp(r){
  if(friendly[r.id]){
    const [title,what,when]=friendly[r.id];
    return {title,what,when};
  }
  const title=r.quantity||r.id;
  if(r.id.startsWith('window_mean_'))return {title,what:'窗口末尾与开头的累计耗时差，除以同窗口新增次数。',when:'计数器来自同一指标系列，期间未重置，且新增次数大于零。'};
  if(r.id.startsWith('io_rate_')||r.id==='engine_token_rates')return {title,what:'同一计数器的窗口增量，除以窗口经过的秒数。',when:'两端来自同一进程或资源，计数器未重置，窗口端点齐全。'};
  if(r.id==='kv_group_reference_size')return {title,what:'每组引用条目数乘每页字节数，再把各组相加。',when:'所有组的布局和计数来自同一次请求快照。'};
  if(r.id==='kv_pool_free_delta')return {title,what:'事件后空闲块数减去事件前空闲块数。',when:'两次快照来自同一池和同一次事件。'};
  if(r.id==='step_overlap_accounting')return {title,what:'通信区间总时长减去与计算重叠的部分。',when:'使用同一设备迭代、已对齐的时钟及去重后的区间。'};
  const what={
    calculation_or_consistency:'这些指标是同一计算或一致性检查的输入或结果。',
    execution_identity_or_aligned_population:'按下列执行身份或样本范围对齐读数，再比较同一次执行或同一可比群体。',
    configuration_or_background:'把运行时实际生效的设置与对应读数配在一起，用于区分运行条件。',
    mechanism_or_statistical_hypothesis:'按下列条件比较两端是否一起变化，并回查相反样本和执行记录。',
  }[r.connection_type]||'按下列条件回查原始记录。';
  return {title,what};
}
function drawBox(root,x,y,w,h,color,top,bottom,callback){
  const wrap=svg('g',{});root.append(wrap);
  wrap.append(svg('rect',{x,y,width:w,height:h,rx:9,fill:'white',stroke:color,'stroke-width':2}));
  wrap.append(svg('text',{x:x+12,y:y+21,fill:color,'font-size':14,'font-weight':700},top));
  const label=bottom.length>42?bottom.slice(0,40)+'…':bottom;
  wrap.append(svg('text',{x:x+12,y:y+43,fill:'#183149','font-size':14},label));
  wrap.append(svg('title',{},bottom));
  if(callback){wrap.setAttribute('class','node');wrap.setAttribute('tabindex','0');wrap.onclick=callback;
    wrap.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();callback()}}}
}
function renderDetail(){
  const n=nodes.get(current);$('focus').textContent=metricLabel(n);
  $('meaning').textContent=n.role+' · '+n.id+'  |  '+metricDefinition(n);
  const sel=$('rule');sel.replaceChildren();
  for(const key of n.relations){const r=rules.get(key);const op=add(sel,'option',relationLabel(r)+' · '+(r.quantity||r.id));op.value=key;}
  if(!n.relations.length)add(sel,'option','查看原始来源').value='';
  sel.value=n.id==='decode_ns'&&n.relations.includes('phase_cost')?'phase_cost':n.relations[0]||'';
  draw();
  if(activeBatch)drawWhole(false);
}
function draw(){
  const n=nodes.get(current), r=rules.get($('rule').value), view=$('view'), detail=$('detail');
  view.replaceChildren();detail.replaceChildren();
  const peers=r?r.metrics.filter(id=>id!==n.id).map(id=>nodes.get(id)):[];
  const hasPeers=peers.length>0, count=hasPeers?peers.length:n.groups.length;
  const height=Math.max(128,count*68+26), mid=height/2;
  view.setAttribute('viewBox','0 0 1130 '+height);
  const edgeColor=r?(r.evidence_status==='conditional_formula'?'#2369ab':'#8855aa'):'#8797a8';
  function line(x,y,x2,y2){view.append(svg('line',{x1:x,y1:y,x2,y2,stroke:edgeColor,'stroke-width':2,'stroke-dasharray':'none'}))}
  line(325,mid,390,mid);
  for(let i=0;i<count;i++)line(710,mid,785,39+i*68);
  drawBox(view,15,mid-27,310,54,colors[n.role],names[n.role],n.id);
  drawBox(view,390,mid-27,320,54,edgeColor,r?relationLabel(r):'回查来源',r?(r.quantity||r.id):'按实际来源和身份回查');
  if(hasPeers)peers.forEach((p,i)=>drawBox(view,785,12+i*68,330,54,colors[p.role],p.role+' '+names[p.role],metricLabel(p),()=>{choose(p.id);chooseRelation(r,p.id)}));
  else n.groups.forEach((id,i)=>drawBox(view,785,12+i*68,330,54,'#536c86',id,groups.get(id).title,()=>{$('group').value=id;renderList()}));
  renderReadout(detail,n,activeBatch?.metrics[n.id]);
  if(r){
    const relation=add(detail,'section','');renderRelationCard(relation,r,n.id,true);
  }else add(detail,'p','目前没有登记连边。可在分布与历史对照中查看独立读数。');
  const source=add(detail,'details','');add(source,'summary','原理、采集来源与原始字段');
  renderSources(source,n);

}
add($('group'),'option','全部来源').value='';
for(const row of groupList){
  add($('group'),'option',row.id+' '+row.title).value=row.id;
  const section=add($('audit'),'article','');add(section,'h3',row.id+' · '+row.title);
  if(row.fields)add(section,'p',row.fields);
  for(const id of row.nodes)button(section,nodes.get(id));
  add(section,'p',row.background);
}
$('counts').textContent=Object.entries(names).map(([k,v])=>k+' '+g.summary.nodes_by_role[k]).join(' ｜ ')+
 ' ｜ '+(g.analysis_extension?g.analysis_extension.base_nodes+' 个基础节点 + '+g.analysis_extension.feature_ids.length+' 个既有记录的分析投影':g.nodes.length+' 个指标节点')+'  ｜ '+g.relations.length+' 条有条件关系；分布与分组分析可同时使用';
$('query').oninput=renderList;$('group').onchange=renderList;$('rule').onchange=()=>{draw();if(activeBatch)drawWhole(false)};
$('reset').onclick=()=>{$('group').value='';$('query').value='';choose('decode_ns')};
function renderPaperPanels(root){
  if(!g.paper_panels)return;
  const missing=g.paper_panels.panels.filter(p=>p.status!=='observed'),availability=$('plot-availability');availability.replaceChildren();add(availability,'h3','当前可用的分布与趋势图');add(availability,'p',(g.paper_panels.panels.length-missing.length)+' 张可展示，'+missing.length+' 张尚缺所需观测。');const omitted=add(availability,'details','');add(omitted,'summary','查看暂不能绘制的图及所需字段');for(const p of missing)add(omitted,'p',p.title+'：'+p.requires.join('、'));
  add(root,'h3','负载特征与执行分析').id='paper-panels';
  add(root,'p','保留论文图的分析对象和坐标含义，使用本次采集重算。缺少字段的图明确留空。');
  const grid=add(root,'div','');grid.className='grid';
  for(const [plotIndex,panel] of g.paper_panels.panels.entries()){
    if(panel.status!=='observed')continue;
    const card=add(grid,'section','');card.className='panel';
    card.dataset.chartId='paper:'+plotIndex;
    const status=add(card,'span',panel.status==='observed'?'已观测':'缺少观测');status.className='plot-status'+(panel.status==='observed'?'':' missing');
    add(card,'h3',panel.title);
    const link=add(card,'a',panel.figure+' · 原文');link.href=panel.source;link.target='_blank';link.rel='noreferrer';
    if(panel.status!=='observed'){card.classList.add('empty-chart');add(card,'p','需要：'+panel.requires.join('、'));add(card,'p',panel.notes);continue}
    const series=panel.series.filter(s=>s.points.length);
    const pts=series.flatMap(s=>s.points),ys=pts.map(p=>p.y??p.count);
    let xmin=Math.min(...pts.map(p=>p.x)),xmax=Math.max(...pts.map(p=>p.x));
    if(xmin===xmax){if(xmin>=0){xmin=0;xmax=Math.max(xmax*1.1,1)}else{xmin-=.5;xmax+=.5}}
    const ymax=Math.max(1,...ys,...pts.map(p=>p.high??0));
    const xx=v=>50+390*(v-xmin)/(xmax-xmin),yy=v=>174-125*v/ymax;
    const chart=svg('svg',{viewBox:'0 0 490 225','aria-label':panel.title});card.append(chart);
    chart.append(svg('line',{x1:50,y1:174,x2:440,y2:174,stroke:'#9bafc3'}));
    chart.append(svg('line',{x1:50,y1:38,x2:50,y2:174,stroke:'#9bafc3'}));
    for(let i=0;i<=4;i++){
      const value=xmin+(xmax-xmin)*i/4;
      chart.append(svg('text',{x:xx(value),y:193,'text-anchor':'middle','font-size':10,fill:'#46607a'},tick(value)));
    }
    chart.append(svg('text',{x:45,y:35,'font-size':10,fill:'#46607a'},tick(ymax)));
    for(const [i,group] of series.entries()){
      const color=['#367fc1','#c87b35','#4b8d65'][i%3];
      chart.append(svg('text',{x:50+i*185,y:17,'font-size':10,fill:color},group.label.slice(0,29)));
      if(panel.kind==='line'){
        chart.append(svg('path',{d:group.points.map((p,j)=>(j?'L ':'M ')+xx(p.x)+' '+yy(p.y)).join(' '),stroke:color,fill:'none','stroke-width':2}));
      }else for(const point of group.points){
        if(panel.kind==='range'){
          chart.append(svg('line',{x1:xx(point.x),y1:yy(point.low),x2:xx(point.x),y2:yy(point.high),stroke:color}));
          const dot=svg('circle',{cx:xx(point.x),cy:yy(point.y),r:4,fill:color});dot.append(svg('title',{},'n='+point.n));chart.append(dot);
        }else{
          const w=panel.kind==='bar'?16:Math.max(2,365/Math.max(24,group.points.length));
          const bar=svg('rect',{x:xx(point.x)-w/2,y:yy(point.y??point.count),width:w,height:174-yy(point.y??point.count),fill:color,'fill-opacity':.5});
          bar.append(svg('title',{},(point.name||point.x)+' · '+(point.y??point.count)));chart.append(bar);
        }
      }
    }
    if(panel.latency_summary){
      const s=panel.latency_summary;
      const byTerminal=Object.entries(s.by_terminal||{});
      add(card,'p','有调用耗时 '+s.observed+' / '+s.total+' 条。'+
        (s.p95_ns!=null?'本批有读数调用的 P95 为 '+tick(s.p95_ns/1e6)+' ms。':
         !s.single_stratum?'P95 需在同一声明比较层内计算。':
         byTerminal.length>1?'P95 按各终态分别计算。':'至少 '+s.min_samples+' 条有效调用才展示 P95。'));
      for(const [terminal, group] of byTerminal){
        const label=terminal==='unknown'?'终态未记录':terminal.replace('finish:','结束原因 ').replace('status:','调用状态 ');
        add(card,'p',label+' · 有耗时 '+group.observed+' / '+group.total+' 条'+
          (group.p95_ns!=null?' · P95 '+tick(group.p95_ns/1e6)+' ms':''));
      }
    }
    add(card,'p',panel.notes);
  }
}
function renderReferenceTrends(root){
  if(!g.batch_analysis)return;
  add(root,'h3','历史参考与当前读数').id='reference-trends';
  add(root,'p','每个点是一个时段或整批的统计量，灰带为合格历史块的 P05–P95。红点表示达到持续偏离条件；橙点表示单次偏离。参考不足只显示读数，不画正常范围。此范围是初步筛查范围，尚非校准过误报率的告警标准。');
  const grid=add(root,'div','');grid.className='grid';
  const views=g.batch_analysis.views;
  const ids=[...new Set(views.flatMap(v=>Object.keys(v.metrics)))].filter(id=>nodes.get(id)?.role==='P'&&views.some(v=>typeof v.metrics[id]?.value==='number'));
  if(!ids.length)add(root,'p','当前没有已映射的数值压力指标。');
  for(const id of ids){
    const n=nodes.get(id),card=add(grid,'section','');card.className='panel';
    add(card,'h3',metricLabel(n));
    const scale=n.unit==='ns'?1e6:1, data=views.map((v,i)=>({v,i,m:v.metrics[id]})).filter(p=>typeof p.m?.value==='number');
    const qualified=data.filter(p=>p.m.reference_low!==undefined).length;
    add(card,'p',qualified?'有合格参考 '+qualified+'/'+data.length+' 个比较单元':'参考不足：当前仅显示本批读数，图中范围是本批最小至最大值。');
    const values=data.flatMap(p=>[p.m.value,p.m.reference_low,p.m.reference_high].filter(x=>typeof x==='number').map(x=>x/scale));
    const observedValues=data.map(p=>p.m.value/scale),unit=scale===1e6?'ms':({percent:'%',count:'个',bytes:'B',tokens:'token'}[n.unit]||n.unit||'');
    let lo=Math.min(...values),hi=Math.max(...values);if(hi===lo){lo-=1;hi+=1}
    const xx=i=>data.length===1?245:55+365*i/(data.length-1),yy=x=>166-115*(x/scale-lo)/(hi-lo);
    const chart=svg('svg',{viewBox:'0 0 490 245','aria-label':metricLabel(n)+'历史参考'});card.append(chart);
    chart.append(svg('line',{x1:45,y1:175,x2:440,y2:175,stroke:'#9bafc3'}));
    for(const [slot,p] of data.entries()){
      if(p.m.reference_low!==undefined){
        chart.append(svg('rect',{x:xx(slot)-7,y:yy(p.m.reference_high),width:14,height:Math.max(1,yy(p.m.reference_low)-yy(p.m.reference_high)),fill:'#bccbd9','fill-opacity':.6}));
      }
      const dot=svg('circle',{cx:xx(slot),cy:yy(p.m.value),r:4,fill:p.m.highlight==='deviation_candidate'?'#c43c38':p.m.status==='deviation_candidate'?'#d28b26':'#347db3',tabindex:0,role:'button',style:'cursor:pointer'});
      dot.append(svg('title',{},p.v.label+' · '+reading(p.m.value)+' '+(n.unit||'')+' · '+p.m.status+' · 参考块 '+p.m.reference_blocks));
      dot.onclick=()=>{$('batch-unit').value=p.v.id;userSelectedNode=false;drawWhole();openNodeCard(id)};chart.append(dot);
      dot.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();dot.onclick()}};
      if(data.length<=4){
        chart.append(svg('text',{x:xx(slot),y:yy(p.m.value)-12,'text-anchor':'middle','font-size':10,fill:'#46607a'},tick(p.m.value/scale)));
      }
      const stride=Math.max(1,Math.ceil(data.length/8));
      if(slot%stride===0||slot===data.length-1){const label=svg('text',{x:xx(slot),y:195,'text-anchor':'middle','font-size':10,fill:'#46607a'},'U'+(slot+1));label.append(svg('title',{},p.v.label));chart.append(label);}
    }
    chart.append(svg('text',{x:45,y:20,'font-size':11,fill:'#46607a'},'本批范围 '+tick(Math.min(...observedValues))+'—'+tick(Math.max(...observedValues))+' '+unit));
    chart.append(svg('text',{x:45,y:225,'font-size':11,fill:'#46607a'},'横轴：有读数的比较单元 · 悬停或点击查看详情'));
    const key=add(card,'details','');key.className='unit-key';add(key,'summary','比较单元对照（'+data.length+' 项）');
    const list=add(key,'ol','');for(const [slot,p] of data.entries())add(list,'li','U'+(slot+1)+' · '+p.v.label+' · '+tick(p.m.value/scale)+' '+unit);
  }
}
function renderAuxiliary(target){
  const root=$('auxiliary-charts');root.replaceChildren();if(!isCharacterization)renderReferenceTrends(root);renderPaperPanels(root);
  add(root,'h3','同一批指标的分布与整批对照');
  add(root,'p','本区和上方关系图使用同一份指标数据。例如 prefill_ns 在上方参与输入工作量、缓存和阶段时间分析，在这里同时展示耗时分布与条件间差异。');
  add(root,'p','所有指标都可做分布和分组分析。图中分别保留计算关系、执行归属与依赖、需验证的机制关系。未确定关系的项保留待查状态。');
  const methods=add(root,'details','');add(methods,'summary','方法来源与适用条件');
  for(const row of g.auxiliary_analysis.methods)add(methods,'p',row.name+'：'+row.use+'。来源 '+row.source);
  const packet=g.distribution_analysis;
  if(!packet){add(root,'p','当前没有提供逐样本分布输入。');return}
  const distributionGrid=add(root,'div','');distributionGrid.className='grid';
  for(const [plotIndex,plot] of packet.plots.entries()){
    const card=add(distributionGrid,'section','');card.className='panel';
    card.dataset.chartId='distribution:'+plotIndex;
    const metric=g.nodes.find(node=>plot.title.startsWith(node.id+' · '));
    add(card,'h3',metric?metricLabel(metric)+plot.title.slice(metric.id.length):plot.title);add(card,'p',plot.note);
    const legend=add(card,'div','');legend.className='plot-legend';
    plot.series.forEach((series,i)=>{const item=add(legend,'span','');item.style.color=['#2675b8','#ca782a','#427f65'][i%3];add(item,'i','');item.append(document.createTextNode(series.label+' · n='+(series.original_count??series.values.length)+(series.original_count>series.values.length?'（展示 '+series.values.length+'）':'')));});
    const chart=svg('svg',{viewBox:'0 0 980 260','aria-label':plot.title});
    card.append(chart);
    const values=plot.series.flatMap(x=>x.values);
    if(!values.length){add(card,'p','缺少本图需要的采样记录');continue}
    let lo=Math.min(...values),hi=Math.max(...values);
    if(plot.kind!=='ecdf'){lo=Math.min(0,lo);hi=Math.max(0,hi)}
    if(lo===hi){lo-=1;hi+=1}
    const xx=v=>90+(v-lo)/(hi-lo)*790;
    chart.append(svg('line',{x1:90,y1:205,x2:880,y2:205,stroke:'#879aad'}));
    if(plot.kind!=='ecdf')chart.append(svg('line',{x1:xx(0),y1:35,x2:xx(0),y2:205,stroke:'#9caec0','stroke-dasharray':'4 4'}));
    for(let i=0;i<=4;i++){
      const v=lo+(hi-lo)*i/4,x=xx(v);
      chart.append(svg('text',{x,y:235,fill:'#486179','font-size':12,'text-anchor':'middle'},v.toFixed(2)));
    }
    chart.append(svg('text',{x:880,y:255,fill:'#486179','font-size':12},plot.unit));
    for(const [i,series] of plot.series.entries()){
      const color=['#2675b8','#ca782a','#427f65'][i%3];
      if(plot.kind==='ecdf'){
        const sorted=[...series.values].sort((a,b)=>a-b);
        if(series.full_distribution&&series.original_count>series.values.length){let cumulative=0,d='M '+xx(series.full_distribution.min)+' 205';for(const bin of series.full_distribution.bins){cumulative+=bin.count;d+=' H '+xx(bin.high)+' V '+(205-165*cumulative/series.full_distribution.count)}chart.append(svg('path',{d,fill:'none',stroke:color,'stroke-width':2}));continue}
        let d='M '+xx(sorted[0])+' 205';
        sorted.forEach((v,j)=>{d+=' H '+xx(v)+' V '+(205-165*(j+1)/sorted.length)});
        chart.append(svg('path',{d,fill:'none',stroke:color,'stroke-width':2}));
      }else{
        const y=55+i*55;
        chart.append(svg('text',{x:10,y:y+4,fill:color,'font-size':12},series.label));
        series.values.forEach((v,j)=>chart.append(svg('circle',{cx:xx(v),cy:y+(j%3-1)*5,r:4,fill:color})));
      }
    }
    if(plot.kind==='ecdf')chart.append(svg('text',{x:8,y:48,fill:'#486179','font-size':12},'累计比例 1'));
  }
  if(g.auxiliary_analysis.node_ids.length){
    const extra=add(root,'details','');add(extra,'summary','先单独看分布、暂不沿边解释的指标').className='section-title';
    add(extra,'p','这些指标仍可分析分布、长尾和分组差异；目前缺少有依据的跨指标连接，所以暂不借它们解释其他指标变慢。');
    for(const id of g.auxiliary_analysis.node_ids){
      const n=nodes.get(id),b=add(extra,'button',n.role+' · '+metricLabel(n));
      b.onclick=()=>openNodeCard(id);
    }
  }
}
function chooseRelation(r,anchor){
  current=anchor;$('rule').value=r.id;draw();
  if(activeBatch)drawWhole(false);
}
function selectRelation(r,anchor=r.metrics[0]){
  openNodeCard(anchor);
  chooseRelation(r,anchor);
  const panel=$('node-card').querySelector('.node-relation-panel');
  renderRelationCard(panel,r,anchor);panel.scrollIntoView({block:'nearest'});
}
function reducerLabel(key){
  return {median:'中位数',p95:'P95',p99:'P99',mean:'平均值',max:'最大值',min:'最小值',sum:'合计',mode:'最常见值',last:'末次读数',count:'计数'}[key]||key||'';
}
function displayReading(node,item){
  if(item?.scope_readings?.length)return item.scope_readings.length+' 组独立范围读数';
  if(item?.value==null)return '暂无读数';
  if(typeof item.value!=='number')return reading(item.value);
  const unit=item.unit??node.unit;
  if(unit==='ns'){
    const magnitude=Math.abs(item.value),scale=magnitude>=1e9?[1e9,'秒']:magnitude>=1e6?[1e6,'ms']:magnitude>=1e3?[1e3,'μs']:[1,'ns'];
    return tick(item.value/scale[0])+' '+scale[1];
  }
  return tick(item.value)+(unit?' '+unit:'');
}
function metricReading(node,item){
  const value=displayReading(node,item),reducer=reducerLabel(item?.reducer);
  return item?.value!=null&&reducer?value+'（'+reducer+'）':value;
}
function promptMetricStatistics(item){
  if(!item)return item;
  const {evidence_refs,...base}=item;
  if(evidence_refs?.length)base.evidence_index={records:evidence_refs.length,examples:evidence_refs.slice(0,3),lookup:'完整证据引用保留在网站当前范围的指标卡片及原件'};
  if(!item.scope_readings?.length)return base;
  return {...base,scope_readings:item.scope_readings.map(scope=>{
    const source=scope.evidence||{},evidence=Object.fromEntries(['capture','rank','artifact','source_sha256','source_file','resource_scope'].filter(key=>source[key]!==undefined).map(key=>[key,source[key]]));
    if(source.measurement?.measurement_id)evidence.measurement_id=source.measurement.measurement_id;
    if(!scope.category_counts?.length)return {...scope,evidence};
    const categories=scope.category_counts,selected=new Map();
    for(const score of [row=>row.count,row=>row.row_duration_sum_us||0,row=>(row.row_duration_sum_us||0)/Math.max(row.count,1)]){
      [...categories].sort((a,b)=>score(b)-score(a)).slice(0,12).forEach(row=>selected.set(row.value,row));
    }
    const rows=[...selected.values()],totalCount=categories.reduce((sum,row)=>sum+row.count,0),totalCost=categories.reduce((sum,row)=>sum+(row.row_duration_sum_us||0),0);
    const {category_counts,...rest}=scope;const sourceEvidence=evidence;
    return {...rest,evidence:sourceEvidence,category_summary:{source_categories:categories.length,source_records:totalCount,native_row_duration_sum_us:totalCost,
      selected_by:'各取频次、原生行累计耗时、单行平均耗时前12类并取并集；完整分类表在网站节点卡片和原件',
      selected_categories:rows,selected_record_count:rows.reduce((sum,row)=>sum+row.count,0),selected_native_row_duration_sum_us:rows.reduce((sum,row)=>sum+(row.row_duration_sum_us||0),0),
      remaining_categories:categories.length-rows.length,source_evidence:sourceEvidence}};
  })};
}
function compactReviewTables(request,focus){
  const warnings=[],warningIndex=new Map();
  for(const unit of request.within_class_evidence.units){const rows=unit.pairs.map(pair=>{const row={...pair};row.id_suffix=row.id.startsWith(unit.unit_id)?row.id.slice(unit.unit_id.length):row.id;row.id_is_suffix=row.id.startsWith(unit.unit_id);delete row.id;row.warning_codes=row.warnings.map(text=>{if(!warningIndex.has(text)){warningIndex.set(text,warnings.length);warnings.push(text)}return warningIndex.get(text)});delete row.warnings;return row});const columns=rows.length?Object.keys(rows[0]):[];unit.pair_columns=columns;unit.pair_rows=rows.map(row=>columns.map(key=>row[key]));delete unit.pairs;}
  for(const unit of request.supplementary_evidence?.unit_metric_observations||[])for(const [metric,entry] of Object.entries(unit.metrics)){if(entry.evidence_id===unit.unit_id+'::'+metric){entry.evidence_id_suffix='::'+metric;delete entry.evidence_id;}}
  for(const plot of request.supplementary_evidence?.distributions||[]){plot.quantile_columns=['q','value'];plot.quantile_curve=plot.quantile_curve.map(p=>[p.q,p.value]);}
  request.copy_encoding={note:'以下是无损表格编码，不是缺失数据。pair_rows每行按pair_columns解释；id_is_suffix=true时完整证据ID为所属unit_id加id_suffix。指标摘要的完整证据ID同样为unit_id加evidence_id_suffix。warning_codes按warning_dictionary的零基索引展开；分位曲线按quantile_columns解释。所有范围统一使用表格编码；统计、配对ID和警告可按列定义完整恢复。',warning_dictionary:warnings};
  return request;
}
function filledPrompt(target,subgraphId=null){
  const completed=g.website?.dataset_review;if(completed?.analysis_payload_sha256===g.website.capture_revision&&completed?.analysis_prompt)return JSON.stringify(completed.analysis_prompt,null,2);
  const prompt=g.hypothesis_prompt;if(!prompt)return '本批尚未生成证据交接内容。';
  const request=JSON.parse(prompt.messages[1].content);
  request.units=request.units.filter(u=>u.id===target.id);
  request.candidates=request.candidates.filter(c=>c.unit===target.id&&(!isCharacterization||c.kind!=='historical_deviation'));
  request.analysis_context={mode:isCharacterization?'workload_characterization':'production_diagnosis',
    source:selectedSource,workload:filterWorkload,unit_id:target.id,
    goal:isCharacterization?'提炼可用于构造负载的条件、因素、实际行为和系统开销':'定位时段变化或新旧机制收益和退化的候选原因',
    historical_anomaly_screening:!isCharacterization};
  request.within_class_evidence.units=request.within_class_evidence.units.map(u=>[target.id,g.profiler_window_analysis?.unit_id,g.profiler_capture_analysis?.unit_id].includes(u.unit_id)?u:{...u,observed_data:{records:[],coverage:'其他范围保留完整配对统计；逐点明细可切换到该范围再复制，不把不同范围拼成联合样本',sampled_pairs:[]}});
  const {edge_coverage:coverageTable,...currentUnit}=target;
  request.current_unit=isCharacterization?{...currentUnit,subgraph:null}:currentUnit;
  request.verification_comparison={contrast:(g.batch_analysis.contrasts||[]).filter(c=>c.status!=='cross_dataset_descriptive_only')[verificationIndex]||null,decision:'not_adjudicated'};
  request.extracted_candidate_subgraphs=extractCandidateNetworks(target);
  if(target.edge_coverage)request.coverage_counting={schema:target.edge_coverage.schema,requests:target.edge_coverage.request_total,profile_window_ranks:target.edge_coverage.window_total||0,profile_capture_ranks:target.edge_coverage.capture_total||0,impact:'本口径观察耗时及其尾部份额，不表示链路造成的独占开销'};
  const pairs=new Map([...(associationReport(target,'execution')?.pairs||[]),...(associationReport(target,'windows')?.pairs||[])].map(p=>[p.id,p]));
  request.subgraph_evidence=request.extracted_candidate_subgraphs.map(part=>({
    subgraph_id:part.id,
    class_association_refs:[...pairs.values()].filter(pair=>part.nodes.includes(pair.left)||part.nodes.includes(pair.right)).map(pair=>pair.id),
    statistical_links:part.edges.filter(e=>e.kind==='statistical').map(e=>{
      const p=pairs.get(e.pair_id);
      return {pair_id:p.id,aligned:p.n,population:p.population,block_associations:p.block_associations,
        examples:p.points.slice(0,3).map(x=>({sample_id:x.sample_id,x:x.x,y:x.y,x_evidence:x.x_evidence,y_evidence:x.y_evidence})),
        evidence_sha256:p.evidence_sha256};
    }),
    execution_links:part.edges.filter(e=>e.evidence_state==='verified').map(e=>({
      relation_id:e.relationship_id,metrics:[e.source,e.target],
      supporting_records:(target.edge_coverage?.pairs[e.relationship_id]||target.verified_execution_pairs?.[e.relationship_id]||[]).filter(p=>p.metrics.includes(e.source)&&p.metrics.includes(e.target)),
    })),
    group_evidence:part.seeds.map(id=>({metric:id,contrast:target.request_pressure_contrasts?.[id]||null})),
  }));
  if(subgraphId){
    request.extracted_candidate_subgraphs=request.extracted_candidate_subgraphs.filter(part=>part.id===subgraphId);
    request.subgraph_evidence=request.subgraph_evidence.filter(part=>part.subgraph_id===subgraphId);
    const selected=request.extracted_candidate_subgraphs[0],members=new Set(selected?.nodes||[]);
    request.candidates=request.candidates.filter(candidate=>candidate.support&&candidate.support.nodes.length===members.size&&candidate.support.nodes.every(key=>members.has(key)));
    request.within_class_evidence.units=request.within_class_evidence.units.map(unit=>({...unit,pairs:unit.pairs.filter(pair=>members.has(pair.left)||members.has(pair.right))}));
    request.focus_subgraph={id:subgraphId,nodes:[...members],comparison_universe:'子图节点与全类其他可配对指标比较，保留符合该范围的所有配对统计'};
    const allowedByUnit=new Map(request.within_class_evidence.units.map(unit=>[unit.unit_id,new Set([...members,...unit.pairs.flatMap(pair=>[pair.left,pair.right])])]));
    request.within_class_evidence.units=request.within_class_evidence.units.map(unit=>{const allowed=allowedByUnit.get(unit.unit_id);return {...unit,observed_data:{...unit.observed_data,records:unit.observed_data.records.map(row=>({...row,metrics:Object.fromEntries(Object.entries(row.metrics).filter(([key])=>allowed.has(key)))})).filter(row=>Object.keys(row.metrics).length)}}});
    const outside=[];
    request.supplementary_evidence.unit_metric_observations=request.supplementary_evidence.unit_metric_observations.map(unit=>{const allowed=allowedByUnit.get(unit.unit_id)||members;return {...unit,metrics:Object.fromEntries(Object.entries(unit.metrics).filter(([key])=>{const keep=allowed.has(key)||nodes.get(key)?.role==='Z';if(!keep)outside.push(key);return keep}))}});
    request.outside_focus={available_metric_ids:[...new Set(outside)],lookup:'其他指标仍在整体分析和网站中；这份提示词集中交接该子图及全类可配对证据。'};

  }
  request.behavior_review=behaviorReview(request.extracted_candidate_subgraphs);
  request.behavior_detection=behaviorDetection(target);
  request.graph_relationship_definitions=g.relations.map(edge=>({
    id:edge.id, metrics:edge.metrics, quantity:edge.quantity, connection_type:edge.connection_type,
    expression:edge.expression, conditions:edge.conditions, support_operands:edge.support_operands,
    source_ids:edge.source_ids, reasoning_basis:edge.reasoning_basis,
  }));
  request.graph_sources={
    acquisition:g.acquisition_source_references||{}, producer:g.producer_sources||{},
    relationship_principles:g.reasoning_principles||{},
  };
  if(g.capture_ingestion){
    const coverage=request.acquisition_coverage||{};
    for(const key of ['request_count','mapped_metrics','unmapped_raw_fields','raw_field_coverage','token_interval_requests','request_path_coverage','gap_counts','missing_reasons','identity_audit','reference_gaps','duplicate_records_removed','structural_missing_policy']){
      if(g.capture_ingestion[key]!==undefined)coverage[key]=g.capture_ingestion[key];
    }
    coverage.note='未映射字段保留为覆盖缺口。空值与拒连原因按原始范围计数。';
    request.acquisition_coverage=coverage;
  }
  const keys=new Set((request.supplementary_evidence?.unit_metric_observations||[{metrics:target.metrics}]).flatMap(u=>Object.keys(u.metrics)));
  if(!request.supplementary_evidence)request.legacy_evidence_warning='旧结果未生成完整图外证据摘要，请用当前后台重新分析；不能认定孤立指标或历史分布已充分审阅。';
  request.selected_association=associationReport(target)?.pairs.find(p=>p.id===withinPairId)||null;
  request.saved_analysis_versions=captureRecords.filter(r=>selectorCatalog&&recordMatches(r)).map(r=>({id:r.id,label:captureLabel(r),capture_content_id:r.capture_content_id,numeric_evidence_loaded:r.id===g.website.capture_id}));
  request.saved_analysis_versions_note='这些是可供另选的分析版本目录。未载入的版本不能用于数值比较或充当历史正常参考；同一原件的不同分析版本不是独立样本。';
  for(const rule of request.behavior_detection.definitions)for(const id of rule.metric_ids)keys.add(id);
  request.metric_definitions=request.metric_definitions.filter(row=>keys.has(row.id)||request.candidates.some(c=>c.observations.some(o=>o.metric===row.id)));
  // Keep all candidate summaries and scalar association statistics. Raw step
  // inventories stay at their evidence source instead of duplicating 250k rows.
  const windowUnit=g.profiler_window_analysis?.unit_id||g.profiler_capture_analysis?.unit_id;
  request.current_unit={id:target.id,label:target.label,sample_count:target.sample_count,sample_unit:target.sample_unit||'requests',record_count:target.record_count};
  request.profile_window_joint_analysis=g.profiler_window_analysis||null;request.profiler_capture_analysis=g.profiler_capture_analysis||null;
  request.whole_graph_candidates=(request.whole_graph_candidates||[]).filter(unit=>unit.unit_id===target.id||unit.unit_id===windowUnit);
  if(subgraphId)request.whole_graph_candidates=[];
  request.within_class_evidence.units=request.within_class_evidence.units.filter(u=>u.unit_id===target.id||u.unit_id===windowUnit).map(u=>({...u,pairs:u.pairs.map(p=>{const {joint_density,...rest}=p;return {...rest,density_reference:{coverage:p.density_coverage,count:p.n}}})}));
  request.supplementary_evidence.unit_metric_observations=request.supplementary_evidence.unit_metric_observations.filter(u=>u.unit_id===target.id||u.unit_id===windowUnit);
  request.handoff_coverage={candidates:'all extracted candidates in the declared whole view and profile windows',associations:'all pair statistics; complete density plots retained on the website under pair IDs',raw_execution:'source-side records identified by source hashes; prompt includes evidence summaries and counterexamples'};
  for(const unit of request.supplementary_evidence.unit_metric_observations)for(const entry of Object.values(unit.metrics))entry.statistics=promptMetricStatistics(entry.statistics);
  for(const candidate of request.candidates){for(const observation of candidate.observations){delete observation.statistics;observation.statistics_ref=observation.evidence_id}candidate.relationships=candidate.relationships.map(relation=>({id:relation.id,definition_ref:relation.id}));}
  request.whole_graph_candidates=(request.whole_graph_candidates||[]).map(unit=>({unit_id:unit.unit_id,counting:unit.counting,subgraphs:unit.subgraphs.map(part=>({nodes:part.nodes,path_kind:part.path_kind,evidence_state:part.evidence_state}))}));
  request.category_evidence_policy='分类频次、累计耗时、平均单行耗时同时保留重点项和其覆盖量，剩余类别的数量与总量仍入交接；完整逐类别表保留在网站及所列原件，不把未展开类别当零或忽略。';
  request.focus_unit=target.id;

  const instructions='按 behavior_review 的适用对象、原件判据及证据等级核对每条候选，分别说明哪些事实已被原件支持、哪些性能影响还需对照。behavior_detection 中 confirmed 只确认该窄判据描述的事实，请引用匹配记录的 measurement_id 并遵守该规则的边界。not_observed_in_checked_records 只适用于通过判据覆盖检查的记录。graph_sources 用于回查节点和边的计算、原理与源码。引用资料只解释机制或测量口径。缺少身份、端点、完整记录或可比条件时列出缺口。未匹配子图按开放线索研判。';
  const modeInstruction=isCharacterization?'本次为开源负载刻画。历史筛查字段不参与判断。区分材料属性与人为到达安排，并给出可调因素、适用条件和可区分解释的C/Z对照。':'本次为线上问题诊断。检查历史参考或版本对照的可比性，同时保留收益、退化和反例。';
  const chartReview=g.website?.dataset_review?.chart_reviews?.[g.website.capture_revision];
  request.chart_evidence_first=chartReview?{charts:chartReview.charts,evidence:chartReview.evidence}:null;
  return prompt.messages[0].content+String.fromCharCode(10,10)+'图表解读与统计证据（先审阅，再分析；AI解读不是独立观测）：'+String.fromCharCode(10)+JSON.stringify(request.chart_evidence_first)+String.fromCharCode(10,10)+modeInstruction+String.fromCharCode(10)+instructions+String.fromCharCode(10)+'以下为当前范围的子图、配对、反例和补充证据：'+String.fromCharCode(10)+JSON.stringify(compactReviewTables(request,target.id));
}
function associationReport(target,population=withinPopulation){
  if(population==='windows'&&target.source_id&&g.profiler_window_analysis?.coverage_by_source?.[target.source_id]?.profiled_requests===0)return null;
  const id=population==='windows'&&(g.profiler_window_analysis?.unit_id||g.profiler_capture_analysis?.unit_id)?(g.profiler_window_analysis?.unit_id||g.profiler_capture_analysis.unit_id):target.id;
  const report=g.within_class_analysis?.units.find(unit=>unit.unit_id===id);
  if(report)for(const pair of report.pairs)if(!pair.seed_comparisons&&pair.seed_comparison_refs)pair.seed_comparisons=Object.fromEntries(Object.entries(pair.seed_comparison_refs).map(([key,index])=>[key,report.contrast_pool[index]]));
  if(report)for(const pair of report.pairs)if(pair.point_encoding==='layout_rows/v1'){
    pair.points=pair.points.map(row=>Object.fromEntries(pair.point_layouts[row[0]].map((key,index)=>{const value=row[index+1];return [key,value&&typeof value==='object'&&Object.keys(value).length===1&&value.$s!==undefined?report.point_strings[value.$s]:value]})));delete pair.point_encoding;
  }
  return report;
}
function associationNeighborhood(target){
  let members=new Set(extractCandidateNetworks(target).flatMap(part=>part.nodes));
  if(withinSeed)members.add(withinSeed);
  for(let hop=0;hop<2;hop++){const next=new Set(members);for(const relation of g.relations)if(relation.metrics.some(key=>members.has(key)))relation.metrics.forEach(key=>next.add(key));members=next;}
  return members;
}
function selectAssociation(pair){associationMode=pair.within_class?'within':'cross';if(pair.within_class||![pair.left_role,pair.right_role].includes(withinRole))withinRole=pair.left_role;withinPairId=pair.id;drawWhole(false);$('within-analysis').scrollIntoView({block:'start',behavior:'smooth'})}
function renderWithinAnalysis(target){
  const root=$('within-analysis');root.replaceChildren();add(root,'h2','2. 类内分析与行为匹配');
  if(withinPopulation==='windows'&&target.source_id&&g.profiler_window_analysis?.coverage_by_source?.[target.source_id]?.profiled_requests===0)withinPopulation='execution';
  const report=associationReport(target);
  if(!report){add(root,'p','本批尚未运行对齐样本的类内分析。后台重新读取后可展示矩阵；现有窗口摘要不足以补出联合样本。');return}
  const policy=g.within_class_analysis.policy;
  const seeds=report.metrics.filter(key=>nodes.get(key).role==='P');
  if(!seeds.includes(withinSeed))withinSeed=(!isCharacterization&&target.subgraph?.seeds?.[0])||(target.descriptive_graphs||[])[0]?.seed||seeds[0];
  add(root,'p','可选择类内或跨类比较；子图指标会与所选范围内所有能正确配对的指标比较，不局限于已有连边。矩阵使用当前范围内按身份对齐的原始记录。选择一个格子查看联合散点、分组对照与证据；统计候选在这里单独展示，保留对应的基础关系供回查。');
  const toolbar=add(root,'div','');toolbar.className='toolbar';
  if(g.profiler_window_analysis?.unit_id||g.profiler_capture_analysis?.unit_id){const label=add(toolbar,'label','联合分析粒度'),select=add(label,'select','');select.id='within-population';
    for(const [value,text] of [['execution','全程请求与执行步骤'],['windows',g.profiler_window_analysis?.unit_id?'请求与 Profiler 采样窗口':'Profiler 采集片段内部']]){const option=add(select,'option',text);option.value=value}
    select.value=withinPopulation;select.onchange=()=>{withinPopulation=select.value;withinPairId=undefined;drawWhole(false)};
  }
  const modeLabel=add(toolbar,'label','联系类型'),mode=add(modeLabel,'select','');mode.id='association-mode';for(const [value,label] of [['within','同类指标内部'],['cross','不同类别之间']]){const option=add(mode,'option',label);option.value=value}mode.value=associationMode;mode.onchange=()=>{associationMode=mode.value;withinPairId=undefined;drawWhole(false)};
  const roleLabel=add(toolbar,'label','从哪类指标出发'),roles=add(roleLabel,'select','');roles.id='within-role';
  if(withinRole==='Z')withinRole='P';
  for(const role of ['C','B','P']){const option=add(roles,'option',role+' '+names[role]+' · '+report.metrics.filter(key=>nodes.get(key).role===role).length+' 项有值');option.value=role}roles.value=withinRole;
  roles.onchange=()=>{withinRole=roles.value;withinPairId=undefined;drawWhole(false)};
  const scopeLabel=add(toolbar,'label','查找范围'),scope=add(scopeLabel,'select','');scope.id='within-scope';
  for(const [value,label] of [['neighborhood','子图指标 × 全部可配对指标'],['all','当前范围全部有值指标']]){const option=add(scope,'option',label);option.value=value}scope.value=withinScope;
  scope.onchange=()=>{withinScope=scope.value;withinPairId=undefined;drawWhole(false)};
  const seedLabel=add(toolbar,'label',isCharacterization?'按哪个开销指标比较':'按哪个压力读数对照'),seedSelect=add(seedLabel,'select','');seedSelect.id='within-seed';
  for(const key of seeds){const option=add(seedSelect,'option',metricLabel(nodes.get(key)));option.value=key}seedSelect.value=withinSeed||'';
  seedSelect.onchange=()=>{withinSeed=seedSelect.value;drawWhole(false)};
  add(root,'p','Z（模型、硬件、配置与生效机制）用于划分可比较的运行条件，不放入类内相关矩阵。有多组Z时，比较各组中C—B—P关系怎样变化；改变C/Z的验证在研判后进行。');
  const neighborhood=associationNeighborhood(target);
  const metrics=report.metrics.filter(key=>nodes.get(key).role!=='Z'&&(associationMode==='cross'||nodes.get(key).role===withinRole));
  const eligible=report.pairs.filter(pair=>pair.within_class===(associationMode==='within')&&(pair.left_role===withinRole||pair.right_role===withinRole)&&metrics.includes(pair.left)&&metrics.includes(pair.right)&&(withinScope==='all'||!neighborhood.size||neighborhood.has(pair.left)||neighborhood.has(pair.right)));
  const choose=eligible.find(pair=>pair.id===withinPairId)||[...eligible].sort((a,b)=>(Number(b.candidate)-Number(a.candidate))||((Math.abs(b.rho||0))-(Math.abs(a.rho||0))))[0];
  withinPairId=choose?.id;
  const layout=add(root,'div','');layout.className='association-layout';const matrixPanel=add(layout,'div',''),pairPanel=add(layout,'div','');pairPanel.id='within-pair-detail';
  add(matrixPanel,'h3',associationMode==='within'?'类内关联矩阵':'跨类关联矩阵');add(matrixPanel,'p','数值为 Spearman ρ；† 表示定义相关或同值，* 表示配对不足。浅灰格无法计算，点击查看原因；对角线不作新关系。');
  if(metrics.length<2){add(matrixPanel,'p',metrics.length?'本范围该类只有一个有值指标，无法计算类内关联。':'本范围该类暂无合格的数值观测。');}
  const scroll=add(matrixPanel,'div','');scroll.className='matrix-scroll';const table=add(scroll,'table','');table.className='association-matrix';table.setAttribute('aria-label','类内关联矩阵');
  const head=add(table,'tr','');add(head,'th','');metrics.forEach((key,index)=>{const cell=add(head,'th','M'+(index+1));cell.title=metricLabel(nodes.get(key))});
  metrics.forEach((left,i)=>{const row=add(table,'tr','');add(row,'th','M'+(i+1));metrics.forEach((right,j)=>{
    const cell=add(row,'td','');if(left===right){add(cell,'button','—').disabled=true;return}
    const pair=eligible.find(p=>(p.left===left&&p.right===right)||(p.left===right&&p.right===left));
    const button=add(cell,'button',pair?.rho==null?'·':pair.rho.toFixed(2)+(pair.structural_coupling?'†':pair.status==='insufficient_pairs'?'*':''));button.dataset.left=left;button.dataset.right=right;
    button.title=metricLabel(nodes.get(left))+' / '+metricLabel(nodes.get(right))+' · 配对 '+(pair?.n||0)+' 条 · '+(pair?.status||'无法在同一人口配对');
    if(pair?.rho!=null){button.style.background=pair.structural_coupling||pair.status==='insufficient_pairs'?'#f0f2f6':'rgba('+(pair.rho>=0?'117,99,190':'52,123,180')+','+(.08+.38*Math.abs(pair.rho))+')';button.style.color='#324360'}else button.style.background='#f0f3f7';
    if(pair?.id===choose?.id)button.classList.add('selected');
    button.onclick=()=>{if(pair)selectAssociation(pair);else{pairPanel.replaceChildren();add(pairPanel,'h3','无法配对');add(pairPanel,'p','当前聚焦模式只比较至少一端属于子图的指标。可切换全部同类互相比较；若仍为空，说明没有同一执行身份和范围的共同观测。')}};
  })});
  const key=add(matrixPanel,'div','');key.className='association-key';metrics.forEach((id,index)=>{const button=add(key,'button','M'+(index+1)+' · '+metricLabel(nodes.get(id)));button.onclick=()=>openNodeCard(id)});
  add(matrixPanel,'p','统计候选的初始筛查：配对数 ≥ '+policy.min_pairs+'，|ρ| ≥ '+policy.candidate_abs_rho+'；定义相关或同值读数不作为新因素发现。该门槛尚未做误报率校准。');
  const findings=eligible.filter(pair=>pair.candidate).sort((a,b)=>Math.abs(b.rho)-Math.abs(a.rho));
  add(matrixPanel,'h3','当前范围的数据联系');const list=add(matrixPanel,'div','');list.className='finding-list';
  if(!findings.length)add(list,'p','当前未筛出新的类内统计候选；仍可点击矩阵检查弱关联、常量和缺口。');
  findings.slice(0,8).forEach(pair=>{const button=add(list,'button',metricLabel(nodes.get(pair.left))+' ↔ '+metricLabel(nodes.get(pair.right))+' · ρ='+pair.rho.toFixed(2));button.onclick=()=>selectAssociation(pair)});
  if(!choose){add(pairPanel,'h3','等待可配对数据');add(pairPanel,'p','可以切换类别、范围或资源实体；缺测不等于没有关系。');return}
  renderAssociationPair(pairPanel,choose);
}
function renderAssociationPair(root,pair){
  const report=associationReport(activeBatch),left=nodes.get(pair.left),right=nodes.get(pair.right),comparison=pair.seed_comparisons[withinSeed];
  const statuses={no_joint_observations:'无法配对',constant_metric:'至少一项为常量，关联系数不可识别',insufficient_pairs:'配对样本不足',definition_related:'定义相关或本批同值，不能作为新的机制发现',descriptive_association:'描述性关联，尚未验证成因'};
  add(root,'h3',metricLabel(left)+' × '+metricLabel(right));
  add(root,'p','配对 '+pair.n+'/'+pair.total_rows+' 条 · ρ '+(pair.rho==null?'不可计算':pair.rho.toFixed(3))+' · '+(statuses[pair.status]||pair.status)).className='pair-summary';
  add(root,'p','人口：'+pair.population+'；独立材料数：'+(pair.independent_units??'未知')+'。有单项读数 '+pair.left_observed+' / '+pair.right_observed+' 条，只有共同记录进入关联统计。');
  const scaleX=left.unit==='ns'?1e6:1,scaleY=right.unit==='ns'?1e6:1;
  const unitName=(node,scale)=>scale===1e6?'ms':node.unit||'原生口径';
  if(pair.points.length){
    const holder=add(root,'div','');holder.className='association-plot';const chart=svg('svg',{viewBox:'0 0 640 315','aria-label':'对齐样本联合散点图'});holder.append(chart);
    const xs=pair.points.map(p=>p.x/scaleX),ys=pair.points.map(p=>p.y/scaleY),density=pair.joint_density;let xl=density?density.x_min/scaleX:Math.min(...xs),xh=density?density.x_max/scaleX:Math.max(...xs),yl=density?density.y_min/scaleY:Math.min(...ys),yh=density?density.y_max/scaleY:Math.max(...ys);if(xl===xh){xl-=1;xh+=1}if(yl===yh){yl-=1;yh+=1}
    const xx=x=>75+490*(x/scaleX-xl)/(xh-xl),yy=y=>235-180*(y/scaleY-yl)/(yh-yl);
    for(let i=0;i<=4;i++){const x=xl+(xh-xl)*i/4,y=yl+(yh-yl)*i/4;chart.append(svg('text',{x:75+490*i/4,y:259,'font-size':11,'text-anchor':'middle',fill:'#70839b'},tick(x)));chart.append(svg('text',{x:65,y:235-180*i/4+4,'font-size':11,'text-anchor':'end',fill:'#70839b'},tick(y)));}
    chart.append(svg('path',{d:'M 75 45 L 75 235 L 575 235',stroke:'#aab8c9',fill:'none'}));
    if(density?.cells?.length){const maxCount=Math.max(...density.cells.map(c=>c.count));for(const cell of density.cells){const cx=density.x_min+(density.x_max-density.x_min)*(cell.x+.5)/density.bins,cy=density.y_min+(density.y_max-density.y_min)*(cell.y+.5)/density.bins;const tile=svg('rect',{x:xx(cx)-490/density.bins/2,y:yy(cy)-180/density.bins/2,width:490/density.bins,height:180/density.bins,fill:'#3c82b5','fill-opacity':.12+.65*Math.log1p(cell.count)/Math.log1p(maxCount)});tile.append(svg('title',{},cell.count+' 条配对记录'));chart.append(tile)}}
    const shownPoints=pair.points.length<=512?pair.points:pair.points.filter((p,i)=>i%Math.ceil(pair.points.length/256)===0||p.x===density?.x_min||p.x===density?.x_max||p.y===density?.y_min||p.y===density?.y_max||p.is_anomaly||p.status==='deviation_candidate');
    for(const point of shownPoints){
      const high=comparison&&(point.targets||report.target_vectors?.[point.targets_ref]||{})[withinSeed]>comparison.threshold;
      const dot=svg('circle',{cx:xx(point.x),cy:yy(point.y),r:4.5,fill:high?'#c98635':'#3c82b5','fill-opacity':.7});
      const coordinates='X '+point.x+' · Y '+point.y;
      const label=point.sample_id?'样本 '+point.sample_id+' · '+coordinates:coordinates;
      dot.append(svg('title',{},[label,point.x_evidence,point.y_evidence].filter(Boolean).join('\n')));
      chart.append(dot);
    }
    chart.append(svg('text',{x:75,y:25,'font-size':11,fill:'#70839b'},'Y '+metricLabel(right)+' ('+unitName(right,scaleY)+')'));
    chart.append(svg('text',{x:75,y:291,'font-size':11,fill:'#70839b'},'X '+metricLabel(left)+' ('+unitName(left,scaleX)+')'));
    add(root,'p','蓝色密度格汇总配对记录，橙点为本批目标P较高组；叠加点保留极值及异常证据。统计使用全部 '+pair.n+' 条配对记录。'+(density?'密度覆盖 '+density.count+' 条。':'旧结果未提供全量密度。')+(pair.density_coverage==='legacy_display_subset'?'旧版密度仅覆盖保留点，需在源端重新分析。':''));
  }
  if(comparison){
    add(root,'h3','按 '+metricLabel(nodes.get(withinSeed))+' 分组对照');add(root,'p','本批较高读数组 '+comparison.high_n+' 条，其余 '+comparison.rest_n+' 条。'+comparison.selection_note);
    if(comparison.state==='insufficient_group_samples')add(root,'p','至少一组少于4条，分组差异仅作展示，证据不足。').className='pair-warning';
    for(const [side,node,scale] of [['left',left,scaleX],['right',right,scaleY]]){
      const stats=comparison[side];if(!stats)continue;
      const holder=add(root,'div','');holder.className='association-plot';const chart=svg('svg',{viewBox:'0 0 640 145','aria-label':metricLabel(node)+'分组中位数及四分位区间'});holder.append(chart);
      let lo=Math.min(stats.high_p25,stats.rest_p25)/scale,hi=Math.max(stats.high_p75,stats.rest_p75)/scale;if(lo===hi){lo-=1;hi+=1}const xx=v=>145+380*(v/scale-lo)/(hi-lo);
      chart.append(svg('text',{x:18,y:20,'font-size':12,fill:'#536b85'},metricLabel(node)+' · '+unitName(node,scale)));
      for(const [group,label,y,color] of [['rest','其余记录',57,'#3c82b5'],['high','较高读数组',100,'#c98635']]){
        const median=group==='high'?stats.high_median:stats.normal_median;chart.append(svg('text',{x:18,y:y+4,'font-size':11,fill:'#71849b'},label));chart.append(svg('line',{x1:xx(stats[group+'_p25']),y1:y,x2:xx(stats[group+'_p75']),y2:y,stroke:color,'stroke-width':5,'stroke-opacity':.45}));chart.append(svg('circle',{cx:xx(median),cy:y,r:5,fill:color}));chart.append(svg('text',{x:xx(median),y:y-12,'text-anchor':'middle','font-size':10,fill:color},tick(median/scale)));
      }
    }
    add(root,'p','点为中位数，线段为P25—P75。按结果选组会引入选择效应，这些差异不构成独立因果验证。');
  }
  const evidence=add(root,'details','');evidence.className='association-evidence';add(evidence,'summary','证据边界、分块和原件引用');
  for(const warning of pair.warnings)add(evidence,'p',warning);
  add(evidence,'p','基础图相关关系：'+(pair.base_relations.map(r=>r.id).join('、')||'当前没有直接定义边；作为独立的统计候选叠加'));
  for(const block of pair.block_associations){
    const stats='n='+block.n+' · ρ='+(block.rho==null?'不可计算':block.rho.toFixed(3));
    add(evidence,'p',block.block_id?block.block_id+' · '+stats:stats);
  }
  if(pair.evidence_sha256)add(evidence,'p','配对证据指纹：'+pair.evidence_sha256);
  const referencedPoints=pair.points.filter(point=>point.x_evidence||point.y_evidence).slice(0,4);
  if(referencedPoints.length){
    const refs=add(evidence,'ul','');
    for(const point of referencedPoints){
      const citations=[point.x_evidence,point.y_evidence].filter(Boolean).join(' / ');
      add(refs,'li',point.sample_id?point.sample_id+' → '+citations:citations);
    }
  }else if(g.bundle_display){
    add(evidence,'p','公开版本未包含原件引用。');
  }
  add(root,'p',pair.warnings.filter(text=>!text.startsWith('统计共同')).join('；')).className='pair-warning';
}

function verifiedPair(target, relationId, left, right){
  return (target.verified_execution_pairs?.[relationId]||[]).some(entry=>
    entry.count>0&&entry.metrics.includes(left)&&entry.metrics.includes(right));
}
const pathTitles={cbp:'C—B—P 链',stage:'阶段子图',cross_stage:'跨阶段子图',window_joint:'请求与设备联合窗口子图',device_profile:'Profiler 设备执行子图'};
function extractCandidateNetworks(target){
  return (target.edge_coverage?.candidates||[])
    .filter(item=>pathTitles[item.path_kind]&&new Set(item.edges.map(e=>e.relationship_id)).size>=2)
    .map((item,index)=>({...item,id:target.id+'::trace::'+index,unit_id:target.id,
      title:item.path_kind==='device_profile'?(item.nodes.every(id=>id.startsWith('communication_'))?'通信时间构成子图':item.nodes.every(id=>id.startsWith('device_step_'))?'计算与通信重叠子图':item.nodes.some(id=>id.includes('allocation')||id.startsWith('pool_')||id.startsWith('profiler_pool_'))?'内存分配与回收子图':'算子与设备执行子图'):pathTitles[item.path_kind],
      edges:item.edges.map(edge=>({...edge,kind:'basis',evidence_state:item.evidence_state||'verified'})),
      seeds:item.nodes.filter(key=>nodes.get(key)?.role==='P'),
      factors:item.nodes.filter(key=>['C','B'].includes(nodes.get(key)?.role)),
      evidence_ids:item.nodes.map(key=>target.id+'::'+key),missing_context:[],causal_effect_estimated:false}));
}
function renderUnresolvedLeads(root,target,parts){
  const covered=new Set(parts.flatMap(part=>part.edges.map(e=>JSON.stringify([e.relationship_id,...[e.source,e.target].sort()]))));
  const edges=Object.entries(target.edge_coverage?.pairs||{}).flatMap(([id,pairs])=>
    pairs.filter(p=>p.state==='verified'&&!covered.has(JSON.stringify([id,...p.metrics])))
      .map(pair=>({id,pair})));
  const deviations=filterKind==='production'?(target.subgraph?.seeds||[]):[];
  if(!edges.length&&!deviations.length)return;
  const details=add(root,'details','');add(details,'summary','待补证据线索 · '+edges.length+' 对单边 · '+deviations.length+' 项历史偏离');
  add(details,'p','这些读数值得回查。凑齐同一执行范围内的两段证据后，再列入正式候选子图。');
  for(const id of deviations)nodeJump(details,nodes.get(id),'历史偏离 · ');
  for(const {id,pair} of edges){
    const label=pair.metrics.map(key=>metricLabel(nodes.get(key))).join(' ↔ ');
    add(details,'button',label+' · '+pair.request_support+' 条请求').onclick=()=>selectRelation(rules.get(id),pair.metrics[0]);
  }
}
function behaviorReview(parts){
  const catalog=g.behavior_diagnostic_catalog;
  const links=parts.map(part=>{
    const relationIds=new Set(part.edges.filter(e=>e.kind==='basis').map(e=>e.relationship_id));
    const workloadProjections=new Set(['analysis:condition_worker','analysis:worker_pressure','analysis:worker_work']);
    const families=catalog.families.map(f=>({id:f.id,label:f.label,
      matched_relationship_ids:[...new Set([...f.relationships.filter(id=>relationIds.has(id)),
        ...(f.id==='batch'?[...relationIds].filter(id=>workloadProjections.has(id)):[])])]
    })).filter(f=>f.matched_relationship_ids.length);
    const familyIds=new Set(families.map(f=>f.id));
    const direct=catalog.entries.filter(b=>b.relationships?.some(id=>relationIds.has(id)));
    const definitions=new Map(g.behavior_detection_definitions.map(rule=>[rule.id,rule]));
    const evaluated=(part.behavior_results||[]).map(row=>({...row,checklist_id:definitions.get(row.rule_id)?.checklist_id}));
    return {
      subgraph_id:part.id, evidence_ids:part.evidence_ids, pressure_seeds:part.seeds,
      rule_results:evaluated,
      state:direct.length||families.length||evaluated.length?'catalog_family_lead':'unmatched_open_lead',
      families,
      direct_behavior_links:direct.map(b=>({id:b.id,matched_relationship_ids:b.relationships.filter(id=>relationIds.has(id))})),
      behavior_ids:catalog.entries.filter(b=>evaluated.some(row=>row.checklist_id===b.id)||(b.relationships?direct.includes(b):familyIds.has(b.family))).map(b=>b.id)
    };
  });
  const selected=new Set(links.flatMap(row=>row.behavior_ids));
  const related=catalog.entries.filter(row=>selected.has(row.id));
  const review=catalog.rule_review;
  const referenceIds=new Set(related.flatMap(row=>row.review.reference_ids));
  const references=Object.fromEntries([...referenceIds].map(id=>[id,review.references[id]]));
  return {schema:catalog.schema, catalog_entry_count:catalog.entries.length,
    rule_review:{...review,references},
    links, related_entries:related,
    unlinked_catalog_entry_count:catalog.entries.length-selected.size,
    unmatched_subgraphs:links.filter(row=>row.state==='unmatched_open_lead').map(row=>row.subgraph_id)};
}
function renderBehaviorEntries(root,entries,target=activeBatch){
  const aliases=new Set(entries.flatMap(row=>row.display_alias_ids||[]));
  for(const row of entries){
    if(aliases.has(row.id))continue;
    const details=add(root,'details','');details.className='behavior-entry';
    add(details,'summary',row.title+' · '+row.id);
    const catalog=g.behavior_diagnostic_catalog.rule_review;
    const {scope,evidence_level,reference_ids}=row.review;
    add(details,'p',catalog.claim_levels[evidence_level]).className='evidence-label';
    const apply=add(details,'p','');add(apply,'b','适用对象 ');apply.append(scope);
    const criterion=add(details,'p','');add(criterion,'b','原件判据 ');criterion.append(row.decision_rule||row.criterion);
    const effect=add(details,'p','');add(effect,'b','影响和排除条件 ');effect.append(row.effect_and_exclusions);
    add(details,'h4','本批读数 · 用于找线索');
    const table=inspectionTable(details,['指标','当前范围读数']);
    for(const id of row.metric_ids){
      const node=nodes.get(id),item=target?.metrics[id],line=add(table,'tr',''),label=add(line,'td','');
      if(node){
        nodeJump(label,node,'',()=>{if($('behavior-dialog').open)$('behavior-dialog').close();focusNode(id)});
        add(label,'small',metricDefinition(node));
      }else add(label,'code',id);
      const value=add(line,'td','');
      add(value,item?.value==null?'span':'strong',node?metricReading(node,item):'暂无对应指标').className='numeric';
      if(item?.total!=null)add(value,'small',item.observed+' / '+item.total+' 条有读数');
    }
    const direct=row.relationships?.length>0;
    const family=g.behavior_diagnostic_catalog.families.find(f=>f.id===row.family);
    const links=(direct?row.relationships:family?.relationships||[]).map(id=>rules.get(id)).filter(Boolean);
    if(links.length){
      add(details,'h4',direct?'该检查项对应的关系':'同类机制的回查入口');
      if(!direct)add(details,'p','这些线来自同类机制。先按本条判据核对，确认是否发生了这项行为。');
      for(const rule of links){
        const link=add(details,'button',relationHelp(rule).title);
        link.onclick=()=>{if($('behavior-dialog').open)$('behavior-dialog').close();selectRelation(rule)};
      }
    }
    const sources=add(details,'details','');add(sources,'summary','原理与来源 · '+reference_ids.length+' 项');
    add(sources,'p',catalog.source_role);
    for(const id of reference_ids){
      const source=catalog.references[id],line=add(sources,'p','');
      const link=add(line,'a',source.title);link.href=source.url;link.target='_blank';link.rel='noreferrer';
      line.append(' · '+source.principle);
    }
    if(row.display_alias_ids?.length||row.related_checklist_ids.length){
      const cross=add(details,'details','');add(cross,'summary','相关检查项');
      if(row.related_checklist_ids.length)add(cross,'p',row.related_checklist_ids.join('、'));
      for(const id of row.display_alias_ids||[]){
        const source=g.behavior_diagnostic_catalog.entries.find(entry=>entry.id===id);
        if(source)add(cross,'p',id+' · '+(source.decision_rule||source.criterion));
      }
    }
  }
}
function renderBehaviorCatalog(){
  const library=$('behavior-library'),catalog=g.behavior_diagnostic_catalog;
  $('behavior-review-method').textContent=catalog.rule_review.method;
  const query=$('behavior-search').value.trim().toLowerCase();
  library.replaceChildren();
  let count=0;
  for(const family of catalog.families){
    const entries=catalog.entries.filter(row=>row.family===family.id&&
      [row.id,row.title,row.decision_rule||row.criterion,row.review.scope,family.label,...(row.display_alias_ids||[])]
        .some(value=>value.toLowerCase().includes(query)));
    if(!entries.length)continue;
    count+=entries.length;
    const group=add(library,'details','');
    group.open=Boolean(query)||library.childElementCount===1;
    add(group,'summary',family.label+' · '+entries.length+' 项');
    renderBehaviorEntries(group,entries);
  }
  $('behavior-library-count').textContent=query?'找到 '+count+' 项来源条目':'共 '+count+' 项来源条目，等义条目合并显示。';
}
function behaviorDetection(target){
  const report=g.batch_analysis?.behavior_detection;
  const definitions=report?.definitions||g.behavior_detection_definitions;
  const ids=new Set(definitions.map(rule=>rule.checklist_id));
  const entries=g.behavior_diagnostic_catalog.entries.filter(row=>ids.has(row.id));
  const sources=g.behavior_diagnostic_catalog.rule_review.references;
  const referenceIds=new Set(entries.flatMap(row=>row.review.reference_ids));
  return {
    schema:'cbpz-behavior-detection/v1', focus_unit:target.id,
    state:report?'evaluated_from_source_rows':'not_evaluated_in_saved_analysis',
    definitions, results:report?.results||[],
    checklist:entries.map(row=>({id:row.id, title:row.title, reference_ids:row.review.reference_ids})),
    references:Object.fromEntries([...referenceIds].map(id=>[id,sources[id]])),
  };
}
function renderBehaviorDetections(target){
  const root=$('behavior-detections');root.replaceChildren();
  add(root,'h2','行为判定');
  const report=behaviorDetection(target), defs=new Map(report.definitions.map(rule=>[rule.id,rule]));
  const confirmed=report.results.filter(row=>row.status==='confirmed');
  const selected=report.results.filter(row=>row.unit_id===target.id);
  add(root,'p',report.state==='not_evaluated_in_saved_analysis'
    ?'这份历史分析还没有行为判定结果。用原始观测重新分析后可查看。'
    :selected.length?'当前范围有 '+selected.length+' 条规则进入检查。'
    :'当前范围缺少可用于自动判定的原始记录。');
  if(report.results.length&&!confirmed.length)add(root,'p','本批合格记录中没有命中已实现的规则。');
  for(const row of confirmed){
    const rule=defs.get(row.rule_id),card=add(root,'details','');card.className='behavior-entry';
    card.open=row.unit_id===target.id;
    add(card,'summary','已确认 · '+rule.title+' · '+row.matched+(row.matched_unit==='requests'?' 个请求':' 条记录'));
    add(card,'p','证据范围 '+row.unit_label+' · 可判 '+row.checked_records+' / '+row.scope_records+' 条');
    add(card,'p',rule.condition);
    add(card,'p',rule.limitation);
    for(const example of row.examples){
      const entry=add(card,'details','');
      add(entry,'summary','原件证据 · '+(example.execution?.request_ref||example.request_ref||example.sample_id));
      for(const [id,value] of Object.entries(example.readings||{})){
        add(entry,'p',metricLabel(nodes.get(id))+' '+displayReading(nodes.get(id),value)+' · '+value.measurement_id);
      }
      add(entry,'pre',JSON.stringify(example.execution||example.cycles||{},null,2));
    }
  }
  const definitions=add(root,'details','');
  add(definitions,'summary','查看 '+report.definitions.length+' 条自动判据、覆盖情况和来源');
  for(const rule of report.definitions){
    const details=add(definitions,'details','');
    const rows=selected.filter(row=>row.rule_id===rule.id);
    const state=rows[0]?.status;
    const status={confirmed:'当前范围已确认',not_observed_in_checked_records:'合格记录未命中',insufficient_evidence:'记录不足以判定'}[state]||'当前范围未评估';
    add(details,'summary',rule.title+' · '+status);
    add(details,'p',rule.condition);
    add(details,'p',rule.limitation);
    for(const row of rows)add(details,'p','可判 '+row.checked_records+' / '+row.scope_records+' 条 · 命中 '+row.matched);
    for(const id of rule.metric_ids)if(nodes.has(id))nodeJump(details,nodes.get(id));
    const checklist=report.checklist.find(row=>row.id===rule.checklist_id);
    for(const id of checklist?.reference_ids||[]){
      const source=report.references[id],line=add(details,'p','');
      const link=add(line,'a',source.title);link.href=source.url;link.target='_blank';link.rel='noreferrer';
      line.append(' · '+source.principle);
    }
  }
}
function pairwiseCurve([x,y],[xx,yy],offset,{radius=9,extraBend=0}={}){
  if(x>xx||x===xx&&y>yy)[x,y,xx,yy]=[xx,yy,x,y];
  if(x===xx){
    const bend=40+Math.abs(yy-y)*.18+extraBend;
    return 'M '+(x-radius)+' '+y+' C '+(x-bend)+' '+y+' '+(xx-bend)+' '+yy+' '+(xx-radius)+' '+yy;
  }
  const gap=xx-x, inset=Math.min(radius,gap*.2);
  return 'M '+(x+inset)+' '+y+' C '+(x+gap*.38)+' '+(y+offset)+' '+(xx-gap*.38)+' '+(yy+offset)+' '+(xx-inset)+' '+yy;
}
function renderCandidateGallery(target){
  const gallery=$('subgraph-gallery');gallery.replaceChildren();
  add(gallery,'h3','候选子图与因素');
  const jump=add(gallery,'div','');jump.className='toolbar';
  for(const [label,id] of [['打开完整阶段图','whole'],['打开系统全图','whole-cross']]){
    add(jump,'button',label).onclick=()=>{
      $('graph-node-scope').value='all';$('graph-node-scope').onchange();
      $(id).scrollIntoView({block:'start',behavior:'smooth'});
    };
  }

  const extracted=extractCandidateNetworks(target);
  $('subgraph-summary').textContent='候选证据子图 · '+extracted.length+' 个';
  const review=behaviorReview(extracted),bySubgraph=new Map(review.links.map(row=>[row.subgraph_id,row]));
  const coverage=$('behavior-coverage');coverage.replaceChildren();
  add(coverage,'h3','行为清单与开放线索');
  add(coverage,'p',review.links.length+' 个候选子图，'+review.unmatched_subgraphs.length+' 个尚无对应的清单类别。清单提示后续核查方向。');
  add(coverage,'p',review.unlinked_catalog_entry_count+' 项清单条目未关联到当前子图。它们仍可按各自判据查原件。');
  add(gallery,'p','先按原件证据提取跨类子图。两段链须在同一可核对执行范围内都有支持。排序保留低频候选，秩相关放在下一步。');
  const toolbar=add(gallery,'div','');toolbar.className='toolbar';
  const ranking=add(add(toolbar,'label','子图排序'),'select','');
  ranking.id='candidate-ranking';
  add(ranking,'option','代表性 · 支持请求数').value='representative';
  add(ranking,'option','影响 · 尾部耗时占比').value='impact';
  ranking.value=candidateRanking;
  ranking.onchange=()=>{candidateRanking=ranking.value;renderCandidateGallery(target);};
  const impact=part=>Math.max(-1,...(part.outcomes||[]).map(x=>x.tail_excess_share??x.observed_share??-1));
  const ordered=[...extracted].sort((a,b)=>candidateRanking==='impact'?
    impact(b)-impact(a)||(b.request_support||0)-(a.request_support||0):
    (b.request_support||0)-(a.request_support||0));
  renderUnresolvedLeads(gallery,target,extracted);
  if(!extracted.length){add(gallery,'p','当前范围暂无具备两段证据的候选子图。可先回查单边和缺测。');return}
  for(const kind of Object.keys(pathTitles)){
    const parts=ordered.filter(row=>row.path_kind===kind);
    if(!parts.length)continue;
    add(gallery,'h3',pathTitles[kind]+' · '+parts.length+' 个');
    const list=add(gallery,'div','');
    let shown=12;
    const more=add(gallery,'button','');
    const render=()=>{list.replaceChildren();
    for(const [index,part] of parts.slice(0,shown).entries()){
      const panel=add(list,'section','');panel.className='panel';panel.dataset.candidateSubgraph=part.id;
      add(panel,'h3',part.title+' · 子图 '+(index+1));
      const copy=add(panel,'button','复制这个子图的分析提示词'),copyStatus=add(panel,'span','');copy.hidden=true;copyStatus.hidden=true;
      copy.onclick=async()=>{const text=filledPrompt(target,part.id);try{await navigator.clipboard.writeText(text);copyStatus.textContent=' 已复制 · 包含本子图、全类可配对指标、支持与反例';}catch(error){$('prompt-preview').value=text;$('prompt-preview').closest('details').open=true;$('prompt-preview').select();copyStatus.textContent=document.execCommand('copy')?' 已复制':' 请在下方预览框中复制';}};

      const behavior=bySubgraph.get(part.id);
      if(behavior.behavior_ids.length){
        const details=add(panel,'details','');
        const familyNames=behavior.families.map(f=>f.label);
        add(details,'summary','相关行为 · '+(familyNames.join('、')||behavior.direct_behavior_links.length+' 项')+' · 待核查');
        for(const family of behavior.families){
          add(details,'p',family.label+' 关联的图关系：'+family.matched_relationship_ids.map(id=>rules.get(id).quantity||id).join('、'));
        }
        for(const match of behavior.direct_behavior_links){
          const line=add(details,'div','');
          add(line,'span',match.id+' · ');
          for(const id of match.matched_relationship_ids){
            const rule=rules.get(id);
            add(line,'button',rule.quantity||id).onclick=()=>selectRelation(rule);
          }
        }
        const results=behavior.rule_results;
        if(!results.length)add(details,'p','匹配到清单线索。本子图缺少可执行判据所需的原件，行为待核查。');
        for(const row of results){
          const state={confirmed:'命中',not_observed_in_checked_records:'合格记录未命中',insufficient_evidence:'证据不足'}[row.status];
          const evidence=add(details,'details','');
          add(evidence,'summary',(row.checklist_id||row.rule_id)+' · '+state+' · '+row.checked_records+'/'+row.scope_records+' 条可判');
          for(const example of row.examples||[])add(evidence,'pre','支持证据 '+JSON.stringify(example));
          for(const example of row.counterexamples||[])add(evidence,'pre','未命中样本 '+JSON.stringify(example));
        }
        const related=new Set(behavior.behavior_ids);
        renderBehaviorEntries(details,review.related_entries.filter(row=>related.has(row.id)),target);
      }else{
        add(panel,'p','开放线索 · 当前子图没有匹配到清单中的行为类别，可继续回查原件。');
      }
      if(part.window_support){
        add(panel,'p','同一采样窗口×rank 支持 '+part.window_support+' / '+(target.edge_coverage.window_total||0)+'；这些窗口中的负载组成、执行行为和设备读数共同进入子图。');
        const inspect=add(panel,'button','查看这个子图的窗口联合分析');inspect.onclick=()=>{withinPopulation='windows';withinPairId=undefined;drawWhole(false);$('within-analysis').scrollIntoView({block:'start'})};
      }else if(part.capture_support){
        add(panel,'p','同一 Profiler 采集片段×rank 支持 '+part.capture_support+' / '+(target.edge_coverage.capture_total||0)+'；保留对应片段的设备工作量与耗时组成。');
        const inspect=add(panel,'button','查看设备片段的类内分析');inspect.onclick=()=>{withinPopulation='windows';withinPairId=undefined;drawWhole(false);$('within-analysis').scrollIntoView({block:'start'})};
      }else if(part.request_support!==undefined){
        add(panel,'p','整条子图同范围支持 '+part.request_support+' / '+target.edge_coverage.request_total+' 条请求，涉及 '+part.context_support+' 个已核对执行范围。');
        for(const o of part.outcomes||[])if(o.tail_excess_share!=null)add(panel,'p',metricLabel(nodes.get(o.metric))+'：这些请求占本范围超过 P90 部分的累计耗时 '+tick(100*o.tail_excess_share)+'%。');
      }else add(panel,'p','历史偏离回查线索，待核查整条路径的执行证据。');
      add(panel,'p','关注读数：'+(part.seeds.map(id=>metricLabel(nodes.get(id))+' · '+metricReading(nodes.get(id),target.metrics[id])).join('；')||'本批统计共同变化，尚未连接到已筛出的压力节点'));
      add(panel,'p','候选因素：'+(part.factors.map(id=>nodes.get(id).role+' '+metricLabel(nodes.get(id))).join('；')||'当前只发现压力指标间的联系，尚未找到C/B因素'));
      const order=['input','queue','prefill','kv','decode','output','throughout'];
      const cols=order.flatMap(stage=>{const ids=part.nodes.filter(id=>nodes.get(id).display_stage===stage),parts=[];
        for(let start=0;start<ids.length;start+=12)parts.push({stage,ids:ids.slice(start,start+12),suffix:ids.length>12?' · '+(Math.floor(start/12)+1):''});return parts;
      });
      const width=Math.max(420,cols.length*205+30),height=Math.max(240,...cols.map(c=>c.ids.length*46+110));
      const wrap=add(panel,'div','');wrap.className='svg-scroll';const mini=svg('svg',{'aria-label':part.title+'候选子图',viewBox:'0 0 '+width+' '+height});wrap.append(mini);
      mini.style.minWidth='0';
      let zoomLevel=100;const zoom=add(panel,'div','');zoom.className='toolbar';const zoomOut=add(zoom,'button','−'),zoomReset=add(zoom,'button','适应页面 · 100%'),zoomIn=add(zoom,'button','＋');
      function setZoom(value){zoomLevel=Math.max(50,Math.min(250,value));mini.style.width=zoomLevel+'%';mini.style.maxWidth='none';zoomReset.textContent=zoomLevel===100?'适应页面 · 100%':zoomLevel+'%';}
      zoomOut.onclick=()=>setZoom(zoomLevel-25);zoomIn.onclick=()=>setZoom(zoomLevel+25);zoomReset.onclick=()=>setZoom(100);
      const positions=new Map();cols.forEach((c,i)=>{
        const columnWidth=(width-30)/cols.length,x=15+(i+.5)*columnWidth;
        mini.append(svg('rect',{x:15+i*columnWidth+4,y:12,width:columnWidth-8,height:height-24,rx:11,fill:'white',stroke:'#dce5ef'}));
        mini.append(svg('text',{x:15+i*columnWidth+14,y:37,fill:'#233f5b','font-size':12,'font-weight':700},({runtime:'Agent runtime / 工具与状态',shared:'worker / 设备 / 通信 / 内存',config:'Z 模型与运行设置'}[c.stage]||(part.path_kind==='device_profile'?part.title.replace('子图',''):stageLabels[c.stage]))+(c.suffix||'')));
        mini.append(svg('text',{x:15+i*columnWidth+14,y:57,fill:'#70839b','font-size':11},c.ids.length+' 个指标'));
        c.ids.forEach((id,j)=>positions.set(id,[x,94+(height-130-(c.ids.length-1)*46)/2+j*46]));
      });
      const bundles=new Map();
      for(const edge of part.edges){const ends=[edge.source,edge.target].sort(),style=edge.evidence_state||edge.kind,key=JSON.stringify([ends,style]);if(!bundles.has(key))bundles.set(key,{source:ends[0],target:ends[1],kind:edge.kind,style,edges:[]});bundles.get(key).edges.push(edge)}
      const lineElements=[],nodeElements=[];
      const edgeHint=add(panel,'p','悬停圆点看指标，点击查看完整卡片；点击连线展开这两个指标之间的全部连接依据。');edgeHint.className='small-copy';const normalHint=edgeHint.textContent;
      const edgeDetail=add(panel,'div','');edgeDetail.hidden=true;
      function emphasize(bundle){
        lineElements.forEach(item=>{item.element.style.opacity=!bundle||item.bundle===bundle?'1':'.12';item.element.setAttribute('stroke-width',item.bundle===bundle?'3':'1.5')});
        nodeElements.forEach(item=>{item.element.style.opacity=!bundle||[bundle.source,bundle.target].includes(item.id)?'1':'.25'});
        edgeHint.textContent=bundle?metricLabel(nodes.get(bundle.source))+' ↔ '+metricLabel(nodes.get(bundle.target))+' · '+bundle.edges.length+' 条'+(bundle.kind==='statistical'?'统计候选':'基础关系'):normalHint;
      }
      const historical=!isCharacterization&&part.seeds.some(id=>target.metrics[id]?.highlight==='deviation_candidate');
      for(const [key,bundle] of bundles){
        const stat=bundle.kind==='statistical',offset=stat?9:-9;
        const d=pairwiseCurve(positions.get(bundle.source),positions.get(bundle.target),offset,{extraBend:stat?18:0});
        const color=stat?'#7563be':bundle.style==='verified'?'#087768':['window_aligned','profile_scope'].includes(bundle.style)?'#326fb0':historical?'#d3263c':'#ce851f';
        const layer=svg('g',{role:'button',tabindex:0,style:'cursor:pointer'});
        layer.append(svg('path',{d,fill:'none',stroke:'transparent','stroke-width':12}));
        const path=svg('path',{d,fill:'none',stroke:color,'stroke-width':1.5,'stroke-dasharray':'none','data-evidence-state':bundle.style,'data-candidate-edge':key});layer.append(path);
        layer.append(svg('title',{},metricLabel(nodes.get(bundle.source))+' ↔ '+metricLabel(nodes.get(bundle.target))+' · '+bundle.edges.length+' 条关系；点击查看全部依据'));
        layer.onpointerenter=()=>emphasize(bundle);layer.onpointerleave=()=>emphasize(null);
        layer.onclick=()=>{
          edgeDetail.hidden=false;edgeDetail.replaceChildren();const close=add(edgeDetail,'button','收起连接详情');close.onclick=()=>{edgeDetail.hidden=true;emphasize(null)};
          add(edgeDetail,'h3',metricLabel(nodes.get(bundle.source))+' ↔ '+metricLabel(nodes.get(bundle.target)));
          for(const edge of bundle.edges){const r=rules.get(edge.relationship_id),entry=add(edgeDetail,'div','');
            add(entry,'p',edge.kind==='statistical'?'统计候选：ρ='+tick(edge.rho)+'，n='+edge.n:(edge.evidence_state==='verified'?'已对上原件 · ':'待核对 · ')+relationLabel(r)+'：'+(r.quantity||r.id)+'；'+r.conditions.join('；'));
            const inspect=add(entry,'button','查看证据与详细定义');inspect.onclick=()=>edge.kind==='statistical'?selectAssociation(associationReport(activeBatch).pairs.find(p=>p.id===edge.pair_id)):selectRelation(r);
          }
        };layer.onkeydown=e=>{if(e.key==='Enter')layer.onclick()};mini.append(layer);lineElements.push({element:path,bundle});
      }
      for(const id of part.nodes){
        const [x,y]=positions.get(id),n=nodes.get(id),seed=part.seeds.includes(id)&&part.path_kind!=='device_profile',red=!isCharacterization&&target.metrics[id]?.highlight==='deviation_candidate';
        const group=svg('g',{role:'button',tabindex:0,style:'cursor:pointer','data-candidate-node':id});
        if(seed)group.append(svg('circle',{cx:x,cy:y,r:21,fill:red?'#d3263c':'#ce851f','fill-opacity':.12}));
        group.append(svg('circle',{cx:x,cy:y,r:seed?12:9,fill:colors[n.role],stroke:seed?(red?'#d3263c':'#ce851f'):'white','stroke-width':seed?3:2}));
        group.append(svg('title',{},n.role+' · '+metricLabel(n)+' · '+metricReading(n,target.metrics[id])));
        group.onpointerenter=()=>{edgeHint.textContent=n.role+' · '+metricLabel(n)+' · '+metricReading(n,target.metrics[id]);lineElements.forEach(item=>item.element.style.opacity=[item.bundle.source,item.bundle.target].includes(id)?'1':'.12')};
        group.onpointerleave=()=>emphasize(null);group.onclick=()=>openNodeCard(id);group.onkeydown=e=>{if(e.key==='Enter')group.onclick()};mini.append(group);nodeElements.push({id,element:group});
      }
      add(panel,'p',part.nodes.length+' 个节点 · '+part.edges.filter(e=>e.kind==='basis').length+' 条原图连线 · '+part.edges.filter(e=>e.kind==='statistical').length+' 条统计候选。同一对节点的同类关系合并显示，点击连线逐条查看，原始关系完整保留。');
      if(part.missing_context.length)add(panel,'p','相关但缺测的端点：'+part.missing_context.map(id=>metricLabel(nodes.get(id))).join('；'));
    }
    more.hidden=shown>=parts.length;more.textContent='继续显示（已展示 '+Math.min(shown,parts.length)+' / '+parts.length+'）';};
    more.onclick=()=>{shown+=12;render();};render();
  }
}
let verificationIndex=0;
function renderVerification(target){
  const root=$('verification-comparison');root.replaceChildren();
  add(root,'p','用改变条件前后的采集比较候选解释：先核对改变的C/Z和固定项，再看B/P是否出现预期变化。时间窗口、rank或资源范围本身不是一项干预。');
  const contrasts=(g.batch_analysis.contrasts||[]).filter(c=>c.status!=='cross_dataset_descriptive_only');
  if(!contrasts.length){add(root,'p',isCharacterization?'本份分析尚无已登记的 C/Z 对照。':'本份结果尚无已登记的新旧机制或 C/Z 对照。');add(root,'p','把可比的前后组和固定条件一起在源端分析，接入后在这里查看。单独接入的时段只展示各自结果。');return}
  verificationIndex=Math.min(verificationIndex,contrasts.length-1);
  const toolbar=add(root,'div','');toolbar.className='toolbar';const label=add(toolbar,'label',filterKind==='production'?'新旧机制或条件对照':'改变 C/Z 前后的对照'),choice=add(label,'select','');choice.id='verification-contrast';
  contrasts.forEach((c,i)=>{const left=g.batch_analysis.views.find(v=>v.id===c.left),right=g.batch_analysis.views.find(v=>v.id===c.right);add(choice,'option',(left?.label||c.left)+' → '+(right?.label||c.right)).value=i});choice.value=verificationIndex;
  choice.onchange=()=>{verificationIndex=Number(choice.value);renderVerification(activeBatch);$('prompt-preview').value=filledPrompt(activeBatch)};
  const c=contrasts[verificationIndex],left=g.batch_analysis.views.find(v=>v.id===c.left),right=g.batch_analysis.views.find(v=>v.id===c.right);
  const condition=add(root,'div','');condition.className='reading-grid';
  for(const [role,title] of [['C','负载条件C'],['Z','运行条件Z']]){
    const item=add(condition,'div','');add(item,'h3',title);
    const values=g.nodes.filter(n=>n.role===role).filter(n=>left?.metrics[n.id]?.value!=null||right?.metrics[n.id]?.value!=null);
    if(!values.length)add(item,'p','本对照没有可比较的'+role+'读数，需回查生效配置及固定条件。');
    for(const n of values){const a=left?.metrics[n.id]?.value,b=right?.metrics[n.id]?.value;add(item,'p',metricLabel(n)+'：'+reading(a)+' → '+reading(b)+(JSON.stringify(a)===JSON.stringify(b)?'（记录值相同）':'（发生变化）'))}
  }
  add(root,'h3','实际行为B与系统压力P如何变化');
  const entries=Object.entries(c.metrics).filter(([id,d])=>['B','P'].includes(nodes.get(id)?.role)&&d.pairs!=null);
  const grid=add(root,'div','');grid.className='grid';
  for(const [id,d] of entries){
    const n=nodes.get(id),scale=n.unit==='ns'?1e6:1,unit=scale===1e6?'ms':n.unit,a=left?.metrics[id],b=right?.metrics[id];
    const panel=add(grid,'section','');panel.className='panel';add(panel,'h3',n.role+' · '+metricLabel(n));
    if(a?.value!=null&&b?.value!=null&&typeof a.value==='number'&&typeof b.value==='number'){
      const av=a.value/scale,bv=b.value/scale,max=Math.max(Math.abs(av),Math.abs(bv),1e-12);
      const plot=svg('svg',{viewBox:'0 0 520 125','aria-label':'改变条件前后 '+metricLabel(n)});panel.append(plot);
      for(const [index,title,v] of [[0,'改变前',av],[1,'改变后',bv]]){const y=30+index*48;plot.append(svg('text',{x:8,y:y+7,'font-size':12,fill:'#52687f'},title));plot.append(svg('rect',{x:70,y:y-8,width:Math.abs(v)/max*270,height:23,rx:4,fill:index?'#426cd4':'#a6b9d8'}));plot.append(svg('text',{x:350,y:y+7,'font-size':12,fill:'#294361'},tick(v)+' '+unit))}
      add(panel,'p','两组各自的'+(a.reducer==='mean'?'均值':a.reducer==='median'?'中位数':a.reducer||'汇总读数')+'；图不表示逐材料配对差值。');
    }
    add(panel,'p',d.pairs+' 份材料配对差值中位数：'+(d.median_delta>0?'+':'')+tick(d.median_delta/scale)+' '+unit+'；升高 '+d.higher+' 份，降低 '+d.lower+' 份。');
  }
  add(root,'h3','能得出什么，还需确认什么');
  add(root,'p','当前状态：已展示观测对照，尚未登记针对候选解释的验证判定。读数变化不能自动确认某个因素；需结合预期响应、配置是否固定、执行顺序、独立重复及质量结果研判。');
  const detail=add(root,'details','');add(detail,'summary','本次对照的适用范围与证据限制');
  for(const text of c.limitations||[])add(detail,'p',text);
  add(detail,'p','这里使用本份分析明确登记的配对对照，不把任意窗口或不同资源直接配成实验。不同采集文件目前需要源端先建立身份、材料和配置兼容的联合对照；网页不自动拼接不兼容的记录。');
}
function savedPairReadings(target){
  const result=new Map(),unit=g.within_class_analysis?.units.find(u=>u.unit_id===target.id),total=target.sample_count;
  if(!unit||!Number.isInteger(total)||total<=0)return result;
  for(const pair of unit.pairs){if(!Number.isInteger(pair.n)||pair.n<=0||pair.n>total)continue;const key=JSON.stringify([pair.left,pair.right].sort());result.set(key,{count:pair.n,total,evidence_sha256:pair.evidence_sha256,unit_id:unit.unit_id})}
  return result;
}
function drawWhole(refreshDetail=true){
  const analysis=g.batch_analysis, target=analysis.views.find(v=>v.id===$('batch-unit').value);
  const detailsRoot=$('execution-details');detailsRoot.replaceChildren();
  if(target?.execution_details){
    const evidence=add(detailsRoot,'details','');
    add(evidence,'summary','请求、步骤与原始证据 · '+target.execution_details.count+' 条');
    const records=target.execution_details.records;
    add(evidence,'p','可回查 '+records.length+' / '+target.execution_details.count+' 条，统计使用全部合格记录。');
    const previous=add(evidence,'button','上一页'), next=add(evidence,'button','下一页');
    const status=add(evidence,'span',''), page=add(evidence,'div','');
    const size=32;let start=0;
    function showPage(){
      page.replaceChildren();
      previous.disabled=start===0;next.disabled=start+size>=records.length;
      status.textContent=' '+(records.length?start+1:0)+'–'+Math.min(start+size,records.length)+' 条';
      for(const raw of records.slice(start,start+size)){
        const sample=target.execution_details.encoding==='layout_rows/v1'?Object.fromEntries(target.execution_details.record_layouts[raw[0]].map((key,i)=>[key,raw[i+1]])):raw;
        const entry=add(page,'details','');
        add(entry,'summary',(sample.request_ref||'验收报告中的请求')+' · '+
          (sample.scheduler_step!=null?'调度步 '+sample.scheduler_step:sample.preemption!=null?'抢占 '+sample.preemption:
            sample.resume_step?.scheduler_step!=null?'恢复步 '+sample.resume_step.scheduler_step:'等待 '+sample.wait_index));
        add(entry,'pre',JSON.stringify(sample,null,2));
      }
    }
    previous.onclick=()=>{start-=size;showPage()};
    next.onclick=()=>{start+=size;showPage()};
    showPage();
  }
  activeBatch=target;renderList();
  $('scope-caption').textContent=target.mode==='window'?'当前：'+target.label:target.id.includes(':resource:')?'当前：指定资源范围':target.id.includes(':condition:')?'当前：一组对照条件':target.id.includes(':execution:')?'当前：执行分片联合排查':'当前：整批观测';
  if(g.bundle_display){const status=$('import-status');status.textContent=g.bundle_display.notice;}
  const root=$('whole');root.replaceChildren();
  const mainIds=new Set(g.main_graph.node_ids),mainRules=g.relations.filter(r=>g.main_graph.relation_ids.includes(r.id));
  const mainStages=['input','queue','prefill','kv','decode','output'];
  const layers=['entry','runtime','engine','shared','config'];
  const coverage=target.edge_coverage;
  const savedReadings=coverage?new Map():savedPairReadings(target);
  const relationshipColors={calculation_or_consistency:'#427fc3',execution_identity_or_aligned_population:'#2b8c7c',configuration_or_background:'#8b70af',mechanism_or_statistical_hypothesis:'#ae8051'};
  const audit=$('edge-coverage-summary');
  if(coverage){
    const verified=Object.values(coverage.pairs).flat().filter(p=>p.state==='verified').length;
    const coobserved=Object.values(coverage.pairs).flat().filter(p=>p.state==='coobserved_only').length;
    audit.textContent='全量 '+coverage.request_total+' 条请求 · '+verified+' 对端点有原件核验 · '+coobserved+' 对仅有同范围读数。展开或聚焦一条边，查看覆盖分子、分母与口径。';
  }else audit.textContent='本包没有逐边执行核验计数；使用同一分析范围已保存的配对统计显示覆盖粗细。颜色表示基础关系类别，粗线只表示读数配对覆盖，不表示已经证实执行关系或成因。';
  renderProfileWindowPanel(target);
  const pairs=new Map(Object.entries(coverage?.pairs||{}).flatMap(([relation,entries])=>
    entries.map(entry=>[JSON.stringify([relation,...entry.metrics]),entry])));
  const evidenceNodes=new Set([...pairs.values()].filter(p=>p.request_support>0).flatMap(p=>p.metrics));
  const edgeGroups=new Map();
  for(const relation of mainRules){
    const ids=[...new Set(relation.metrics)].sort();
    for(const [index,left] of ids.entries()){
      for(const right of ids.slice(index+1)){
        const key=JSON.stringify([left,right]);
        const pair=pairs.get(JSON.stringify([relation.id,left,right]));
        if(!edgeGroups.has(key))edgeGroups.set(key,{left,right,links:[]});
        edgeGroups.get(key).links.push({relation,pair});
      }
    }
  }
  const hasReading=id=>{const item=target.metrics[id];return item?.value!=null||Boolean(item?.scope_readings?.length)};
  const seeds=new Set(target.subgraph?.seeds||[]);
  const supported=[...edgeGroups.entries()].filter(([,edge])=>hasReading(edge.left)&&hasReading(edge.right)).map(([key,edge])=>{
    const verified=edge.links.some(link=>link.pair?.state==='verified');
    const hasPair=edge.links.some(({pair})=>pair?.request_support||pair?.window_support||pair?.capture_support||pair?.request_coobserved);
    return {key,edge,verified,seeded:seeds.has(edge.left)||seeds.has(edge.right),hasPair:hasPair||savedReadings.has(key)};
  }).filter(row=>row.hasPair).sort((a,b)=>Number(b.seeded)-Number(a.seeded)||Number(b.verified)-Number(a.verified));
  function focusedPath(){
    const result=new Set(),endpoints=new Set(userSelectedNode?[current]:[]);
    const seed=supported.find(({edge})=>!userSelectedNode||edge.left===current||edge.right===current);
    if(seed){endpoints.add(seed.edge.left);endpoints.add(seed.edge.right);}
    for(const {key,edge} of supported){
      if(result.size===8)break;
      if(!endpoints.has(edge.left)&&!endpoints.has(edge.right))continue;
      if(userSelectedNode&&edge.left!==current&&edge.right!==current)continue;
      result.add(key);
    }
    return result;
  }
  function renderNetwork(root,stageKeys,axis,pathKeys,pathNodes){
    root.replaceChildren();
    // Keep the full definition available independently of the observed-node
    // filter; categorical readings and configuration values also count as data.
    const included=id=>graphNodeScope==='all'||(graphNodeScope==='focus'?pathNodes.has(id):hasReading(id));
    const connectedReadings=new Map();
    for(const edge of edgeGroups.values())if(hasReading(edge.left)&&hasReading(edge.right)){
      connectedReadings.set(edge.left,(connectedReadings.get(edge.left)||0)+1);
      connectedReadings.set(edge.right,(connectedReadings.get(edge.right)||0)+1);
    }
    const orderNodes=list=>list.sort((a,b)=>Number(hasReading(b.id))-Number(hasReading(a.id))
      ||(connectedReadings.get(b.id)||0)-(connectedReadings.get(a.id)||0));
    const columns=stageKeys.map(key=>({key,list:orderNodes(g.nodes.filter(n=>mainIds.has(n.id)&&included(n.id)&&n[axis]===key))}));
    const width=stageKeys.length*230+40;
    const stageHeight=Math.max(200,...columns.map(c=>expandedStages.has(c.key)?c.list.length*33+95:145));
    const band=axis==='display_stage'?{
      key:'throughout',list:orderNodes(g.nodes.filter(n=>mainIds.has(n.id)&&included(n.id)&&n.display_stage==='throughout'&&n.display_lifecycle_bridge))
    }:null;
    const bandOpen=band&&expandedStages.has(band.key),bandTop=stageHeight+5;
    const bandColumns=Math.max(1,Math.min(band?.list.length||0,Math.floor((width-100)/36)));
    const bandStep=(width-62)/bandColumns;
    const bandHeight=bandOpen?86+Math.max(0,Math.ceil(band.list.length/bandColumns)-1)*33:104;
    const height=band?bandTop+bandHeight+14:stageHeight;
    root.setAttribute('viewBox','0 0 '+width+' '+height);
    const positions=new Map();
    function drawGroup(c,x,y,panelWidth,panelHeight,place){
      const open=expandedStages.has(c.key);
      root.append(svg('rect',{x,y,width:panelWidth,height:panelHeight,rx:12,fill:'white',stroke:'#dbe4ed','data-network-group':c.key}));
      const head=svg('g',{role:'button',tabindex:0,style:'cursor:pointer','aria-expanded':open});
      head.append(svg('text',{x:x+12,y:y+25,fill:'#233f5b','font-size':13,'font-weight':700},(open?'− ':'+ ')+stageLabels[c.key]));
      head.append(svg('text',{x:x+12,y:y+45,fill:'#586e84','font-size':11},c.list.length+' 个指标'));
      head.onclick=()=>{if(open)expandedStages.delete(c.key);else expandedStages.add(c.key);drawWhole(false)};
      head.onkeydown=e=>{if(e.key==='Enter')head.onclick()};root.append(head);
      const collapsed=[x+102,y+82];
      c.list.forEach((n,j)=>positions.set(n.id,[...(open?place(j):collapsed),n]));
      if(!open)root.append(svg('circle',{cx:collapsed[0],cy:collapsed[1],r:13,fill:'#dbe5ee',stroke:'#7690a6'}));
    }
    columns.forEach((c,i)=>{
      const x=18+i*230;
      drawGroup(c,x,14,208,stageHeight-28,j=>[x+102,92+j*33]);
    });
    if(band)drawGroup(band,18,bandTop,width-62,bandHeight,
      j=>[18+(j%bandColumns+.5)*bandStep,bandTop+69+Math.floor(j/bandColumns)*33]);
    const edgeLayer=svg('g',{class:'network-edges'});
    const traceLayer=svg('g',{class:'network-edge-trace','aria-hidden':'true'});
    const nodeCircles=new Map();
    let endpoints=[];
    function inspectEdge(path,ids,lineWidth){
      endpoints.forEach(id=>nodeCircles.get(id)?.classList.remove('network-endpoint'));
      endpoints=ids;
      endpoints.forEach(id=>nodeCircles.get(id)?.classList.add('network-endpoint'));
      edgeLayer.classList.toggle('is-inspecting',Boolean(path));
      traceLayer.replaceChildren();
      if(!path)return;
      const attributes={d:path.getAttribute('d'),fill:'none','stroke-linecap':'round'};
      traceLayer.append(svg('path',{...attributes,stroke:'white','stroke-width':lineWidth+5}),
        svg('path',{...attributes,stroke:path.getAttribute('stroke'),'stroke-width':lineWidth+1.7}));
    }
    root.append(edgeLayer,traceLayer);
    const focused=userSelectedNode&&positions.has(current);
    for(const [key,{left,right,links}] of edgeGroups){
      if(graphNodeScope==='focus'&&!pathKeys.has(key))continue;
      if(!positions.has(left)||!positions.has(right))continue;
      if(focused&&current!==left&&current!==right)continue;
      const visible=links;
      if(!visible.length)continue;
      const ranked=[...visible].sort((a,b)=>Number(b.pair?.state==='verified')-Number(a.pair?.state==='verified')
        ||(b.pair?.request_support||0)-(a.pair?.request_support||0)
        ||((b.pair?.window_support||0)-(a.pair?.window_support||0))
        ||((b.pair?.capture_support||0)-(a.pair?.capture_support||0))
        ||Number(b.pair?.state==='coobserved_only')-Number(a.pair?.state==='coobserved_only'));
      const {relation,pair}=ranked[0], requestCount=pair?.request_support||0;
      const source=focused&&current===right?right:left,targetId=source===left?right:left;
      const [x,y,sourceNode]=positions.get(source),[xx,yy,targetNode]=positions.get(targetId);
      if(x===xx&&y===yy)continue;
      const verified=pair?.state==='verified',windowAligned=Boolean(pair?.window_support||pair?.capture_support),coobserved=pair?.state==='coobserved_only';
      const windowCount=pair?.window_support||0,windowTotal=pair?.window_total||0,captureCount=pair?.capture_support||0,captureTotal=pair?.capture_total||0;
      const mappedRequests=pair?.request_coobserved||0;
      const saved=savedReadings.get(JSON.stringify([left,right].sort()));
      const supportRatio=requestCount>0?requestCount/pair.request_total:windowCount>0?windowCount/windowTotal:captureCount>0?captureCount/captureTotal:mappedRequests>0?mappedRequests/pair.request_total:saved?saved.count/saved.total:0;
      const observedEndpoints=Number(hasReading(left))+Number(hasReading(right));
      if(observedEndpoints!==2)continue;
      const lineWidth=supportRatio>.8?2.1:supportRatio>.5?1.7:supportRatio>.2?1.35:1;
      const defaultOpacity=verified||windowAligned||saved?.82:.5;
      const relevant=!focused||source===current||targetId===current;
      const curve=pairwiseCurve([x,y],[xx,yy],-9,{radius:8});
      const path=svg('path',{d:curve,
        fill:'none',stroke:relationshipColors[relation.connection_type]||'#71869b','stroke-dasharray':'none',
        'stroke-width':lineWidth,'stroke-opacity':focused&&relevant?.95:defaultOpacity,
        'stroke-linecap':'round','vector-effect':'non-scaling-stroke','data-request-support':requestCount,'data-request-coobserved':mappedRequests,
        'data-edge-source':source,'data-edge-target':targetId,'data-paired-records':saved?.count||0,'data-paired-total':saved?.total||0,
        'data-evidence-state':pair?.state||'evidence_missing','data-observed-endpoints':observedEndpoints,'data-window-support':windowCount,'data-capture-support':captureCount,'data-support-unit':requestCount>0?'request':windowCount>0?'window_rank':captureTotal?'capture_rank':'basis',style:'cursor:pointer'});
      const state=verified?'执行记录支持':windowAligned?(windowCount?'同窗联合观测':'同采集片段观测'):coobserved?'同范围读数':saved?'已保存的同范围配对读数':'基础关系定义';
      const percent=(count,total)=>total>0?(100*count/total).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%（'+count+'/'+total+'）':'分母未建立';
      const counters=[];
      if(saved){counters.push('同范围配对记录覆盖 '+percent(saved.count,saved.total));counters.push('来源：当前范围的已保存配对统计；只支持共同读数，不确认执行机制或因果');if(saved.evidence_sha256)counters.push('配对证据指纹 '+saved.evidence_sha256.slice(0,16))}
      if(mappedRequests)counters.push('请求配对覆盖 '+percent(mappedRequests,pair.request_total));
      if(requestCount)counters.push('执行证据覆盖 '+percent(requestCount,pair.request_total));
      if(windowCount)counters.push('联合窗口×rank覆盖 '+percent(windowCount,windowTotal));
      if(captureCount)counters.push('设备片段×rank覆盖 '+percent(captureCount,captureTotal));
      if(mappedRequests)counters.push('请求覆盖率统计可配对记录；机制发生次数需查看对应事件判据');
      if(windowCount||captureCount)counters.push('设备覆盖率按窗口/片段计数；同窗各rank不是独立重复实验');
      const countText=counters.join('；')||(observedEndpoints===2?'两端都有读数；尚无同一次执行或同窗口配对':observedEndpoints===1?'一端已有读数，另一端本批缺测':'本批两端暂无读数');
      const label=metricLabel(sourceNode)+' ↔ '+metricLabel(targetNode)+'；'+state+'；'+countText+'；'+links.length+' 条关系';
      const edge=svg('g',{class:'network-edge',role:'button',tabindex:0,'aria-label':label,style:'cursor:pointer'});
      edge.append(svg('title',{},label),path,svg('path',{d:curve,fill:'none',stroke:'transparent','stroke-width':12,class:'network-edge-hit'}));
      let tip=document.getElementById('network-edge-tooltip');
      if(!tip){tip=document.createElement('div');tip.id='network-edge-tooltip';tip.setAttribute('role','tooltip');tip.hidden=true;Object.assign(tip.style,{position:'fixed',zIndex:10000,pointerEvents:'none',maxWidth:'390px',padding:'12px 15px',background:'#17324d',color:'white',borderRadius:'9px',boxShadow:'0 6px 24px #17324d33',fontSize:'13px',lineHeight:'1.7',whiteSpace:'pre-line'});document.body.append(tip);}
      const moveTip=event=>{const box=event?.clientX!=null?{x:event.clientX,y:event.clientY}:edge.getBoundingClientRect();tip.style.left=Math.max(8,Math.min(box.x+16,innerWidth-tip.offsetWidth-12))+'px';tip.style.top=Math.max(8,Math.min(box.y+16,innerHeight-tip.offsetHeight-12))+'px';};
      const highlight=event=>{inspectEdge(path,[source,targetId],lineWidth);tip.textContent=metricLabel(sourceNode)+' ↔ '+metricLabel(targetNode)+String.fromCharCode(10)+state+String.fromCharCode(10)+(counters.join(String.fromCharCode(10))||countText);tip.hidden=false;moveTip(event);};
      const reset=()=>{inspectEdge(null,[],0);tip.hidden=true;};
      edge.onpointerenter=highlight;edge.onpointermove=moveTip;edge.onpointerleave=reset;edge.onfocus=highlight;edge.onblur=reset;
      edge.onclick=()=>{
        selectRelation(relation,source);
        if(links.length>1){
          const panel=$('node-card').querySelector('.node-relation-panel');
          const list=add(panel,'details','');add(list,'summary','这对节点的 '+links.length+' 条关系');
          for(const link of links)add(list,'button',relationLabel(link.relation)).onclick=()=>selectRelation(link.relation,source);
        }
      };
      edge.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();edge.onclick()}};
      edgeLayer.append(edge);
    }
    for(const c of band?[...columns,band]:columns){
      if(!expandedStages.has(c.key))continue;
      for(const n of c.list){
        const [cx,cy]=positions.get(n.id),item=target.metrics[n.id];
        const selected=n.id===current&&userSelectedNode;
        const circle=svg('circle',{cx,cy,r:selected?12:8,fill:colors[n.role],
          stroke:selected?'#243e59':'white','stroke-width':selected?3:1,
          'fill-opacity':item?.value!=null||item?.scope_readings?.length||evidenceNodes.has(n.id)?1:.5,
          tabindex:0,role:'button','data-network-node':n.id,'aria-label':metricLabel(n)+' · '+metricReading(n,item),style:'cursor:pointer'});
        circle.append(svg('title',{},n.role+' · '+metricLabel(n)+' · '+metricReading(n,item)));
        circle.onclick=()=>openNodeCard(n.id);circle.onkeydown=e=>{if(e.key==='Enter')circle.onclick()};
        nodeCircles.set(n.id,circle);root.append(circle);
      }
    }
  }
  renderActiveNetworks=()=>{
    const observed=g.nodes.filter(n=>mainIds.has(n.id)&&(target.metrics[n.id]?.value!=null||target.metrics[n.id]?.scope_readings?.length)).length;
    const pathKeys=focusedPath(),pathNodes=new Set([...pathKeys].flatMap(key=>{
      const {left,right}=edgeGroups.get(key);return [left,right];
    }));
    const empty=graphNodeScope==='focus'&&!pathKeys.size;
    $('focused-empty').hidden=!empty;$('stage-networks').hidden=empty;
    $('graph-node-scope-caption').textContent=graphNodeScope==='focus'
      ?pathKeys.size+' 对相关配对 · 优先显示有执行记录的相连指标'
      :graphNodeScope==='all'?'完整定义 '+mainIds.size+' 个节点 · 其中 '+observed+' 个有读数'
        :'本批 '+observed+' 个有读数的节点';
    renderNetwork(root,mainStages,'display_stage',pathKeys,pathNodes);
    renderNetwork($('whole-cross'),layers,'display_layer',pathKeys,pathNodes);
  };
  renderActiveNetworks();
  renderAuxiliary(target);
  renderCandidateGallery(target);
  renderWithinAnalysis(target);
  renderBehaviorDetections(target);
  renderVerification(target);
  if($('prompt-preview'))$('prompt-preview').value=filledPrompt(target);renderChartReadings();
  const counts=Object.values(target.metrics).reduce((a,v)=>(a[v.status]=(a[v.status]||0)+1,a),{});
  const contrast=analysis.contrasts.find(c=>c.right===target.id), delta=contrast?.metrics.decode_ns?.median_delta;
  $('batch-summary').textContent=target.label+' ｜ '+target.sample_count+' '+(target.sample_unit||'个调用')+(target.record_count!==undefined?' · '+target.record_count+' 条观测样本':'')+' ｜ 已映射 '+Object.values(target.metrics).filter(m=>m.value!=null||m.scope_readings?.length).length+
    ' 个指标'+(isCharacterization?'':' ｜ 历史偏离候选 '+Object.values(target.metrics).filter(m=>m.highlight==='deviation_candidate').length+
    ' ｜ 参考不足 '+(counts.reference_insufficient||0))+(delta===undefined?'':' ｜ 同材料配对 decode 中位差 '+(delta/1e6).toFixed(1)+' ms（描述性）')+
    '。';
  $('batch-boundaries').replaceChildren();for(const text of analysis.limitations)add($('batch-boundaries'),'p',text);
  if(refreshDetail)draw();
}
if(g.batch_analysis?.views.length){
  $('batch').hidden=false;
  for(const v of g.batch_analysis.views)add($('batch-unit'),'option',v.label).value=v.id;
  const wholeView=g.batch_analysis.views.find(v=>v.id===g.batch_analysis.default_view_id)||g.batch_analysis.views.find(v=>v.mode==='dataset'&&![':execution:',':condition:',':resource:'].some(marker=>v.id.includes(marker)))||g.batch_analysis.views[0];
  $('batch-unit').value=wholeView.id;
  if(filterKind==='production'&&wholeView.id!=='unloaded'){
    $('production-period-controls').hidden=false;
    for(const v of g.batch_analysis.views.filter(v=>v.id===wholeView.id||v.mode==='window'))add($('production-period'),'option',v.mode==='window'?v.label:'整批生产观测').value=v.id;
    $('production-period').value=wholeView.id;
    $('production-period').onchange=()=>{$('batch-unit').value=$('production-period').value;withinPairId=undefined;resetManualSelection()};
  }
  $('expand-stages').onclick=()=>{[...Object.keys(stageLabels),'anchors'].forEach(k=>expandedStages.add(k));drawWhole(false)};
  $('collapse-stages').onclick=()=>{expandedStages.clear();drawWhole(false)};
  $('export-evidence').onclick=async()=>{
    const text=filledPrompt(activeBatch);$('prompt-preview').value=text;
    try{await navigator.clipboard.writeText(text);$('prompt-status').textContent=' 已复制，可直接粘贴给GPT';}
    catch(error){$('prompt-preview').closest('details').open=true;$('prompt-preview').select();const copied=document.execCommand('copy');$('prompt-status').textContent=copied?' 已复制':' 请在预览框中按 Ctrl+C 复制';}
  };
  function resetManualSelection(){
    userSelectedNode=false;$('node-card').hidden=true;drawWhole();
  }
  $('clear-node-selection').onclick=resetManualSelection;
  $('graph-node-scope').onchange=()=>{graphNodeScope=$('graph-node-scope').value;resetManualSelection()};
  $('batch-unit').onchange=()=>{withinPairId=undefined;resetManualSelection()};
  drawWhole();
}
$('open-behavior-library').onclick=()=>{$('behavior-dialog').showModal();renderBehaviorCatalog();$('behavior-search').focus()};
$('close-behavior-library').onclick=()=>$('behavior-dialog').close();
$('behavior-search').oninput=renderBehaviorCatalog;
choose('decode_ns');

const decisions=g.website?.anomaly_decisions||[];
const journalReview=g.rule_journal_analysis;
const formalEvents=g.website?.formal_events;
const journalFormalRule=g.website?.journal_formal_rule;
const diagnosticOrigin={fixture:'软件夹具',historical:'历史观测',observed:'本次观测',unspecified:'来源未声明',
  literature:'文献',implementation:'实现资料'};
const optionStates={candidate:'待验证',beneficial:'已见收益',no_clear_benefit:'无明确收益',worse:'变差',
  not_triggered:'未触发',failed:'试验失败',inconclusive:'证据不足'};
function diagnosticTerms(root,style,fields){
  const list=add(root,'dl','');list.className=style;
  for(const [label,value,note,tone] of fields){
    const term=add(list,'div','');if(tone)term.className=tone;
    add(term,'dt',label);add(term,'dd',String(value));
    if(note)add(term,'small',note);
  }
  return list;
}
function diagnosticExcerpt(ref){
  return journalReview?.evidence_rows?.[ref.sha256+'@'+ref.locator];
}
function diagnosticMilliseconds(ns){
  return (ns/1e6).toLocaleString('zh-CN',{maximumFractionDigits:6})+' ms';
}
function journalTiming(item){
  if(item.rule!=='E03/v1'||item.interval_ns?.length!==2||!item.interval_ns.every(Number.isSafeInteger))return null;
  const [left,right]=item.interval_ns;
  const cfg=item.evidence.map(diagnosticExcerpt).find(row=>row?.kind==='slo_configuration')?.data?.config;
  const last=item.evidence.map(diagnosticExcerpt).find(row=>row?.kind==='client_frame'&&row.data.receive_ns===right
    &&row.attempt_id===item.attempt_id);
  const limit=Number(cfg?.itl_ms)*1e6;
  if(cfg?.itl_statistic!=='max'||!Number.isSafeInteger(limit)||limit<=0||right-left<=limit)return null;
  const ready=last&&item.problem?.evidence?.map(diagnosticExcerpt).find(row=>row?.kind==='asgi_output_ready'
    &&row.clock_domain===item.clock_domain&&row.data.attempt_id===item.attempt_id
    &&row.data.client_run_id===last.run_id&&row.data.data_index===last.data.data_index
    &&row.data.data_sha256===last.data.data_sha256&&Number.isSafeInteger(row.data.ready_ns)
    &&right-Math.max(left,row.data.ready_ns)===item.problem.exposed_ns);
  return {left,right,limit,gap:right-left,ready:ready?.data.ready_ns};
}
function diagnosticEvidence(root,ref,rows=journalReview?.evidence_rows){
  const row=rows?.[ref.sha256+'@'+ref.locator];
  const proof=add(root,'details','');proof.className='diagnostic-raw';
  const kindLabels={slo_configuration:'本次门槛',capture_rules:'启用的规则',client_send_boundary:'客户端发送',
    client_frame:'客户端收块',client_terminal:'客户端终态',asgi_output_ready:'ASGI 输出就绪',asgi_delivery_closed:'ASGI 完整性',
    an17_batch_open:'预填充批开始',an17_batch_close:'预填充批结束',an17_copy_begin:'KV 拷贝开始',
    an17_copy_complete:'KV 拷贝完成',an17_receiver_usable:'KV 接收可用',
    an17_other_ready:'其他依赖就绪记录',an17_dependency_check:'消费者探查',
    an17_consume:'实际消费',an17_first_output_join:'首包汇合',an19_submitted:'尝试提交',an19_entered:'实际推理工作量',
    an19_terminal:'尝试终态',an19_native_error:'原生错误记录',an19_error_echo:'错误打印',an19_coverage_closed:'尝试清单关闭',
    an20_window_open:'配对合同与配置',an20_request_start:'请求开始',an20_generation_start:'生成开始',
    an20_output_commit:'最终 token 提交',an20_generation_end:'生成结束',an20_request_terminal:'请求终态',
    an20_window_closed:'配对窗口关闭'};
  add(proof,'summary',[kindLabels[row?.kind],ref.artifact,ref.locator].filter(Boolean).join(' · '));
  add(proof,'small','SHA-256 '+ref.sha256);
  if(!row){
    add(proof,'p','按文件摘要及原始位置核对归档。');
    return;
  }
  add(proof,'pre',JSON.stringify(row,null,2));
  if(!g.website?.capture_id||!g.website.journal_source_digests?.includes(ref.sha256)){
    add(proof,'p','本站可查看判定摘录。原文件由采集端按摘要和行号提供。');
    return;
  }
  const button=add(proof,'button','读取采集原始行');button.type='button';
  const raw=add(proof,'pre','');raw.hidden=true;raw.className='journal-raw-line';raw.setAttribute('aria-live','polite');
  button.onclick=async()=>{
    button.disabled=true;raw.hidden=false;raw.textContent='正在核对原件摘要…';
    try{
      const params=new URLSearchParams({capture:g.website.capture_id,sha256:ref.sha256,line:ref.locator.slice(5)});
      const response=await fetch('/api/journal-line?'+params,{headers:{'X-CBPZ-Token':g.website.api_token}});
      if(!response.ok)throw new Error('原件缺失或摘要校验失败');
      raw.textContent=await response.text();
    }catch(error){raw.textContent=error.message;button.disabled=false;}
  };
}
function diagnosticOption(root,option,historical=false){
  const block=add(root,'details','');block.className='diagnostic-option';
  add(block,'summary',(historical?'历史对照 · ':'')+(optionStates[option.status]||option.status)+' · '+option.change);
  diagnosticTerms(block,'diagnostic-meta',[
    ['适用条件',option.conditions],['来源',option.source],
    ['验证状态',(optionStates[option.status]||option.status)+' · '+(diagnosticOrigin[option.origin]||option.origin)],
    ['记录作用域',option.event?.scope||'—'],['结果',option.result?.summary||'收益与代价未知'],
  ]);
  for(const ref of [...(option.source_evidence||[]),...(option.result?.evidence||[])])diagnosticEvidence(block,ref);
}
function diagnosticConditionReview(root,review,historicalIds=new Set()){
  const keys={comparison_contract:'冻结同一任务、工作量及输出质量的对照合同',workload:'实际工作量',
    outcome:'与同一尝试绑定的设备 OOM 终态',configuration_change:'可修改代理配置',
    proxy_buffering_evidence:'代理缓冲证据',read_path:'实际读取路径'};
  const condition=(key,value)=>key+'='+value;
  const checks=add(root,'details','');checks.className='diagnostic-option';
  add(checks,'summary','措施条件核对 · '+review.matches.length+' 项匹配');
  diagnosticTerms(checks,'diagnostic-meta',[
    ['已证查询条件',Object.entries(review.conditions).map(([key,value])=>condition(key,value)).join(' · ')],
    ['措施库 SHA-256',g.website?.solution_db_sha256??'未知'],
  ]);
  for(const item of review.decisions){
    if(historicalIds.has(item.id)||item.status!=='excluded')continue;
    add(checks,'p',item.id);
    const missing=item.missing.map(key=>(keys[key]||key)+'（'+condition(key,item.requirements[key])+'）');
    const mismatched=item.mismatched.map(key=>condition(key,item.requirements[key]));
    if(missing.length)add(checks,'p','缺证项　'+missing.join(' · '));
    if(mismatched.length)add(checks,'p','条件不符　'+mismatched.join(' · '));
  }
  if(!review.matches.length)add(checks,'p','本次暂无适用候选。措施收益与代价未知。');
  for(const option of review.matches)diagnosticOption(checks,option);
}
function diagnosticOptions(root,options,item,review){
  if(review){
    if(options.length)add(root,'p','以下是同一定位问题的既有对照，适用范围限其原试验。');
    for(const option of options)diagnosticOption(root,option,true);
    diagnosticConditionReview(root,review,new Set(options.map(option=>option.id)));
    return;
  }
  if(!options.length){
    add(root,'p',!item.problem?'定位到具体环节后可匹配方案。':
      g.website?.solution_lookup_failed?'方案库读取失败。':'本问题暂无方案记录。');
    return;
  }
  for(const option of options)diagnosticOption(root,option);
}
function renderFormalAssessments(root){
  const assessments=formalEvents.assessments;
  const ruleStatus={met:'满足 AN17 等待判据',not_met:'未满足 AN17 等待判据',unknown:'AN17 等待无法判定'};
  const consumerStatus={covered:'完全覆盖 · 无直接等待',exposed:'已暴露等待',unknown:'等待时长未知'};
  const businessStatus={no_direct_impact:'无直接影响',affected:'影响成立',unknown:'业务后果证据不足'};
  const contractStatus={not_supplied:'未提供适用合同',within_limit:'合同未违约',violated:'合同违约',unknown:'合同状态未知'};
  add(root,'h3','缓存加载、等待与业务后果').className='formal-heading';
  add(root,'p',formalEvents.dispatch.edition+' · '+diagnosticOrigin[formalEvents.origin]);
  const controls=add(root,'div','');controls.className='formal-controls';
  const rules=add(add(controls,'label','按正式规则'),'select','');
  add(rules,'option','全部规则').value='';
  for(const rule of Object.values(formalEvents.rules)){
    add(rules,'option',rule.assignment_key+' · '+rule.title).value=rule.assignment_key;
  }
  const outcome=add(add(controls,'label','等待或业务后果'),'select','');
  for(const [value,label] of [['','全部'],['covered','消费者完全覆盖'],['wait_unknown','等待无法判定'],
    ['unknown','业务后果证据不足'],
    ['affected','业务影响成立'],['no_direct_impact','业务无直接影响']])add(outcome,'option',label).value=value;
  const status=add(controls,'p','');status.setAttribute('role','status');
  const list=add(root,'div','');list.className='diagnostic-list';
  const unjudgedHeading=add(root,'h4','等待证据不足');
  const unjudged=add(root,'div','');unjudged.className='diagnostic-list';
  const entries=[];
  for(const event of assessments){
    const rule=formalEvents.rules[event.rule];
    const card=add(event.rule_state==='unknown'?unjudged:list,'article','');card.className='diagnostic-card';
    card.id='event-'+encodeURIComponent(event.id);
    entries.push({event,card});
    const header=add(card,'div','');header.className='diagnostic-card-header';
    const name=add(header,'div','');
    add(name,'h3',event.rule+' · '+event.subtype);
    add(name,'span',event.object_id+' · '+event.run_id.slice(0,8)).className='diagnostic-object';
    add(header,'span',ruleStatus[event.rule_state]).className='diagnostic-chip';
    const copy=diagnosticMilliseconds(event.operation.copy_ns);
    const usable=diagnosticMilliseconds(event.operation.copy_to_usable_ns);
    const exposure=event.consumer.exposure_ns==null?'':(' · '+diagnosticMilliseconds(event.consumer.exposure_ns));
    diagnosticTerms(card,'diagnostic-fields',[
      ['负载条件',event.condition],['加载操作','已发生 · 拷贝 '+copy+' · 至接收可用 '+usable],
      ['消费者暴露',consumerStatus[event.consumer.state]+exposure],
      ['业务后果',businessStatus[event.business.state]],['合同评价',contractStatus[event.contract]],
    ]);
    const detail=add(card,'details','');detail.className='diagnostic-detail';
    add(detail,'summary','查看事件与原件');
    diagnosticTerms(detail,'diagnostic-meta',[
      ['软件子型',event.subtype],['加载事实',event.operation.description],['运行 ID',event.run_id],
      ['服务代际',event.epoch],['批 ID',event.object_id],
      ['计时时钟',event.clock_domain],['消费者依据',event.consumer.description],['业务依据',event.business.description],
      ['TTFT 增量',event.business.ttft_delta_ns==null?'—':diagnosticMilliseconds(event.business.ttft_delta_ns)],
      ['正式事件定义',rule.title],['目录谓词',rule.predicate],['合同口径',rule.contract_predicate],['清单 SHA-256',formalEvents.dispatch.sha256],
    ]);
    const keys=new Set();
    for(const [title,refs] of [['加载原件',event.operation.evidence],['消费者原件',event.consumer.evidence||[]],
      ['业务原件',event.business.evidence||[]]]){
      const unique=refs.filter(ref=>{
        const key=ref.sha256+'@'+ref.locator;
        if(keys.has(key))return false;
        keys.add(key);return true;
      });
      if(unique.length)add(detail,'h4',title);
      for(const ref of unique)diagnosticEvidence(detail,ref,formalEvents.evidence_rows);
    }
  }
  function filter(){
    let shown=0;
    let unknownShown=0;
    for(const {event,card} of entries){
      const matches={covered:event.consumer.state==='covered',wait_unknown:event.rule_state==='unknown'};
      card.hidden=Boolean((rules.value&&event.rule!==rules.value)||(outcome.value&&
        !(matches[outcome.value]??(event.business.state===outcome.value))));
      if(!card.hidden){
        shown++;
        if(event.rule_state==='unknown')unknownShown++;
      }
    }
    unjudgedHeading.hidden=unknownShown===0;
    unjudged.hidden=unknownShown===0;
    status.textContent='显示 '+shown+' / '+assessments.length+' 条加载记录';
  }
  rules.onchange=outcome.onchange=filter;filter();
  if(formalEvents.outside_display_scope?.length)add(root,'p','另有 '+formalEvents.outside_display_scope.length+' 批不符合本面板的展示范围。');
}
function renderOomAttempts(root,analysis){
  const {report,evidence_rows}=analysis;
  const states={device_oom_terminated:'设备 OOM 终止',success:'成功完成',recovered_completed:'恢复后完成',
    non_device_failure:'非设备失败',unknown:'证据不足',deployment_only:'仅部署启动'};
  const workloadLabels={batch_size:'批量',input_tokens:'输入 token',requested_output_tokens:'请求输出 token',active_experts:'活动专家'};
  if(report.origin==='fixture')add(root,'p','以下为 CPU 软件夹具中的 AN19 判定。真机原件缺证。');
  for(const run of report.runs){
    add(root,'h3','推理尝试 · '+run.run_id.slice(0,8)).className='formal-heading';
    const n=run.population;
    if(n)diagnosticTerms(root,'diagnostic-stats',[
      ['已列尝试 / 适用推理',n.listed+' / '+n.eligible,n.inapplicable+' 次仅部署或不适用','diagnostic-stat'],
      ['设备 OOM 终止 / 可判',n.device_oom_terminated+' / '+n.decidable,'同一尝试按原生错误 ID 去重','diagnostic-stat alert'],
      ['完成尝试',n.completed,'其中 '+n.recovered_completed+' 次恢复后完成','diagnostic-stat'],
      ['适用但证据不足',n.eligible_unknown,n.non_device_failure+' 次非设备失败另计','diagnostic-stat caution'],
    ]);
    else add(root,'p','尝试清单覆盖未通过核对。分母与命中数未知。');
    if(run.roster_line)diagnosticEvidence(root,run.roster_line,evidence_rows);
    const list=add(root,'div','');list.className='diagnostic-list';
    for(const attempt of run.attempts){
      const item=add(list,'details','');item.className='diagnostic-option';
      add(item,'summary',attempt.attempt_id+' · '+states[attempt.state]);
      const w=attempt.actual_workload;
      const workload=w?Object.entries(w).map(([key,value])=>(workloadLabels[key]||key)+' '+value).join(' · '):'未知';
      const retry=run.retry_links.find(link=>link.child_id===attempt.attempt_id);
      diagnosticTerms(item,'diagnostic-meta',[
        ['实际工作量',workload],['配置',attempt.configuration_id||'未知'],
        ['生效设备预算',attempt.device_budget_bytes==null?'未知':attempt.device_budget_bytes+' B'],
        ['设备 OOM 错误 / 重复原生记录 / 日志回显',
          [attempt.unique_native_device_oom,attempt.duplicate_native_rows,attempt.linked_log_prints].map(v=>v??'未知').join(' / ')],
        ['成功时延',attempt.successful_latency_ns==null?'—':diagnosticMilliseconds(attempt.successful_latency_ns)],
        ['分配对象 / 失败阶段',(attempt.allocation_object??'未知')+' / '+(attempt.failure_stage??'未知')],
      ]);
      if(retry)add(item,'p',retry.same_logical_retry?'重试自 '+retry.parent_id+' · 前一尝试 '+states[retry.parent_outcome]:'重试父子关系待核');
      if(attempt.unknown_reason)add(item,'p',attempt.unknown_reason);
      const review=g.website?.oom_solution_reviews?.[run.run_id]?.[attempt.attempt_id];
      if(review)diagnosticConditionReview(item,review);
      else if(attempt.predicate_hit&&g.website?.solution_lookup_failed)add(item,'p','措施库读取失败。');
      for(const ref of attempt.lines)diagnosticEvidence(item,ref,evidence_rows);
    }
  }
}
function renderPairedGeneration(root,analysis){
  const labels={ttft_ns:'服务侧 TTFT',mean_output_gap_ns:'最终 token 平均间隔',
    generation_span_ns:'生成时长',output_throughput_tps:'最终输出吞吐'};
  const states={degraded:'投机退化',improved:'投机改善',equal:'相等',unknown:'无法判定',inapplicable:'不适用'};
  const {counts,pairs,evidence_rows}=analysis;
  add(root,'h3','AN20/v1 · 普通自回归与投机解码').className='formal-heading';
  add(root,'p',analysis.dispatch.edition+' · '+diagnosticOrigin[analysis.origin]+' · 预选端点用于配对判定。');
  if(analysis.origin==='fixture')add(root,'p','此批使用合成计时，共用 '+analysis.independent_run_pairs+' 组运行对。真机收益和阶段归因待测。');
  diagnosticTerms(root,'diagnostic-stats',[
    ['登记 / 适用配对',counts.pairs+' / '+counts.applicable,counts.inapplicable+' 个不适用','diagnostic-stat'],
    ['有数值 / 方向可判',counts.measured+' / '+counts.decidable,counts.improved+' 个改善，'+counts.equal+' 个相等','diagnostic-stat'],
    ['投机退化',counts.degraded,'时间增大或吞吐降低','diagnostic-stat alert'],
    ['无法判定',counts.unknown,counts.indistinguishable+' 个误差范围含零，均另列于可判分母之外','diagnostic-stat caution'],
  ]);
  const controls=add(root,'div','');controls.className='formal-controls';
  const endpoint=add(add(controls,'label','预选端点'),'select','');
  add(endpoint,'option','全部').value='';
  for(const id of new Set(pairs.map(pair=>pair.primary_metric).filter(Boolean)))
    add(endpoint,'option',labels[id]).value=id;
  const judgment=add(add(controls,'label','判定'),'select','');
  add(judgment,'option','全部').value='';
  for(const [id,label] of Object.entries(states))add(judgment,'option',label).value=id;
  const status=add(controls,'p','');status.setAttribute('role','status');
  const list=add(root,'div','');list.className='diagnostic-list';
  const entries=[];
  const measure=(key,value)=>value==null?'—':key.endsWith('_ns')?diagnosticMilliseconds(value):
    value.toLocaleString('zh-CN',{maximumFractionDigits:6})+' token/s';
  for(const pair of pairs){
    const card=add(list,'article','');card.className='diagnostic-card';
    entries.push({card,pair});
    const header=add(card,'div','');header.className='diagnostic-card-header';
    add(header,'h3',pair.id);
    add(header,'span',states[pair.state]).className='diagnostic-chip';
    const primary=pair.metrics[pair.primary_metric]||{};
    diagnosticTerms(card,'diagnostic-fields',[
      ['预选端点',labels[pair.primary_metric]||'未知'],
      ['普通 AR',measure(pair.primary_metric,primary.ar)],
      ['投机臂',measure(pair.primary_metric,primary.speculative)],
      ['差值（投机减 AR）',measure(pair.primary_metric,primary.delta)],
    ]);
    if(pair.reason)add(card,'p',pair.reason);
    const detail=add(card,'details','');detail.className='diagnostic-detail';
    add(detail,'summary','查看两臂端点与采集原行');
    diagnosticTerms(detail,'diagnostic-meta',Object.entries(pair.metrics).map(([key,m])=>[
      labels[key],['普通 AR '+measure(key,m.ar),'投机 '+measure(key,m.speculative),'差值 '+measure(key,m.delta),
        m.relative==null?null:'相对变化 '+m.relative.toLocaleString('zh-CN',{style:'percent',maximumFractionDigits:4}),
        m.bounds?'误差区间 '+m.bounds.map(v=>measure(key,v)).join(' 至 '):null].filter(Boolean).join(' · '),
    ]));
    for(const [id,label] of [['ar','普通 AR'],['speculative','投机臂']]){
      const arm=pair.arms[id];
      const block=add(detail,'details','');block.className='diagnostic-option';
      add(block,'summary',label+' · '+(arm?.run_id||'缺该臂原件'));
      if(!arm)continue;
      diagnosticTerms(block,'diagnostic-meta',[
        ['批 ID',arm.batch_id],['尝试 ID',arm.attempts.join('、')||'未知'],
        ['该臂选定端点',labels[arm.selected_metric]||'未知'],
        ['合同 SHA-256',arm.contract_sha256||'未知'],['计时时钟',arm.clock||'未知'],
      ]);
      for(const terminal of arm.terminal_records)diagnosticTerms(block,'diagnostic-meta',[
        ['原件上报终态',terminal.reported_status||'未知'],
        ['原件上报最终 token',terminal.reported_output_tokens_actual??'未知'],
      ]);
      for(const ref of arm.refs)diagnosticEvidence(block,ref,evidence_rows);
    }
  }
  function filter(){
    let shown=0;
    for(const {card,pair} of entries){
      card.hidden=Boolean((endpoint.value&&endpoint.value!==pair.primary_metric)||(judgment.value&&judgment.value!==pair.state));
      if(!card.hidden)shown++;
    }
    status.textContent='显示 '+shown+' / '+pairs.length+' 个配对工作点';
  }
  endpoint.onchange=judgment.onchange=filter;filter();
}
function renderDiagnosticOverview(){
  const root=$('anomaly-decisions');
  const heading=add(root,'div','');heading.className='diagnostic-heading';
  const title=add(heading,'div','');
  add(title,'h2','诊断总览');
  const located=decisions.filter(item=>item.problem).length;
  const n=journalReview?.impact;
  const counts=journalReview?.counts;
  const optionsFor=item=>g.website?.solution_records?.[item.problem?.id]||[];
  const reviewFor=item=>g.website?.solution_reviews?.[item.problem?.id];
  const candidatesFor=item=>(reviewFor(item)?.matches||optionsFor(item)).filter(o=>o.status==='candidate');
  const proposed=new Set(decisions.flatMap(item=>candidatesFor(item).map(o=>o.id))).size;
  const oomAnalysis=g.website?.oom_analysis;
  const pairing=g.website?.paired_generation;
  const origin=diagnosticOrigin[pairing?.origin||oomAnalysis?.report.origin||journalReview?.origin]||(decisions.length&&decisions.every(item=>item.origin==='historical')?'历史观测':'');
  if(origin){const chip=add(heading,'span',origin);chip.className='diagnostic-chip';}
  if(g.website?.anomaly_decision_error)add(title,'p',g.website.anomaly_decision_error);
  else if(formalEvents)add(title,'p','各加载记录可回查 AN17 等待判定及业务后果。');
  else if(oomAnalysis)add(title,'p','按推理尝试查看 AN19/v1 终态及原行。');
  else if(pairing)add(title,'p','按预选端点查看配对判定，分别回查两臂原件。');
  else if(n)add(title,'p',n.violations
    ?n.violations+' 次超限影响 '+n.affected_attempts+' 次尝试。'+located+' 次已定位到执行或交付区段，'+n.unknown_causes+' 次原因未知。'
    :'本次规则覆盖的可判记录中未发现超限。');
  else if(decisions.length)add(title,'p','当前结果有 '+decisions.length+' 条有来源的异常记录。适用范围和判定条件见每条详情。');
  else add(title,'p',g.website?.capture_id?'当前结果未提供结构化异常判定。':'选择并应用一份分析结果后可查看诊断。');
  if(g.website?.formal_event_error)add(root,'p',g.website.formal_event_error);
  if(g.website?.oom_error)add(root,'p',g.website.oom_error);
  if(g.website?.paired_generation_error)add(root,'p',g.website.paired_generation_error);
  const oom=g.website?.oom_evidence_gap;
  if(oom&&!pairing){
    const gap=add(root,'details','');gap.className='diagnostic-option';
    add(gap,'summary',oom.assignment_key+' · '+(oomAnalysis?'设备 OOM 终止判据':'设备 OOM 终止 · 缺证'));
    if(!oomAnalysis)add(gap,'p','当前结果缺少可按同一尝试连接的工作量、原生设备 OOM 与未完成终态。适用尝试、可判尝试和命中数均未知。');
    diagnosticTerms(gap,'diagnostic-meta',[
      ['正式规则',oom.title],['目录判据',oom.predicate],['最小原件',oom.minimum_originals],
      ['派发',oom.edition+' · '+oom.route],['清单 SHA-256',oom.sha256],
    ]);
  }
  if(oomAnalysis)renderOomAttempts(root,oomAnalysis);
  if(pairing)renderPairedGeneration(root,pairing);
  if(formalEvents){
    const loads=formalEvents.counts;
    diagnosticTerms(root,'diagnostic-stats',[
      ['缓存加载已发生',loads.loads,'单次必要加载的批','diagnostic-stat'],
      ['满足 AN17 等待 / 可判',loads.met+' / '+loads.decidable,'其他必需依赖已就绪时实际等待 KV','diagnostic-stat alert'],
      ['加载完全覆盖',loads.not_met,'消费者等待为 0','diagnostic-stat'],
      ['等待无法判定',loads.unknown,'另列于可判分母之外','diagnostic-stat'],
    ]);
    renderFormalAssessments(root);
  }
  if(journalFormalRule)add(root,'p',journalFormalRule.assignment_key+' · '+journalFormalRule.subtype+' · '+journalFormalRule.edition);
  if(n&&counts&&(!formalEvents||decisions.length))diagnosticTerms(root,'diagnostic-stats',[
    ['发现异常',n.violations,'命中区间数','diagnostic-stat alert'],
    ['已定位区段',located,n.unknown_causes+' 次超限原因未知','diagnostic-stat'],
    ['受影响 / 可判尝试',n.affected_attempts+' / '+n.decidable_attempts,counts.negative+' 次未超限','diagnostic-stat'],
    ['无法判定',n.unknown_attempts,counts.inapplicable?counts.inapplicable+' 次另记为不适用':'未计入可判分母','diagnostic-stat caution'],
  ]);
  if(formalEvents&&journalFormalRule&&counts&&!decisions.length)
    add(root,'p','同一分析包的 AN01 客户端文本块子型：'+counts.negative+' 次未超限，'+counts.unknown+' 次无法判定。');
  const links=add(root,'div','');links.className='diagnostic-links';
  if(n?.intervals)add(links,'a','查看本批间隔分布').href='#supplementary-stage';
  if(proposed)add(links,'a','候选方案 · '+proposed+' 项待验证').href='#first-pending-option';
  if(journalReview?.unknown_attempts?.length){
    const unknown=add(root,'details','');add(unknown,'summary','查看证据不足的尝试');
    for(const row of journalReview.unknown_attempts){
      add(unknown,'p',row.attempt_id);
      const reasons={duplicate_event_or_sequence_gap:'原始行序号存在缺口或重复',incomplete_client_endpoints:'缺完整客户端发送或终止边界',
        malformed_visible_text_frame:'可见文本帧格式无效',missing_max_text_gap_contract_or_E03_coverage:'缺少判定合同或 E03 采集覆盖'};
      add(unknown,'p',row.reasons.map(code=>reasons[code]||code).join('；'));
    }
  }
  if(!decisions.length)return;
  const list=add(root,'div','');list.className='diagnostic-list';
  let firstPending;
  for(const item of decisions){
    const timing=journalTiming(item),options=optionsFor(item);
    const card=add(list,'article','');card.className='diagnostic-card';
    card.id='anomaly-'+encodeURIComponent(item.id);
    const header=add(card,'div','');header.className='diagnostic-card-header';
    const name=add(header,'div','');add(name,'h3',item.anomaly);
    if(item.attempt_id){
      const object=add(name,'span','尝试 '+item.attempt_id.slice(0,8));object.className='diagnostic-object';
      object.title=item.affected_object;
    }
    const chip=add(header,'span',item.problem?'已定位区段':'原因未知');
    chip.className='diagnostic-chip '+(item.problem?'located':'unknown');
    const gap=timing?diagnosticMilliseconds(timing.gap):item.observation;
    const excess=timing?'超过门槛 '+diagnosticMilliseconds(timing.gap-timing.limit):'总体影响未统计';
    const problem=item.problem?.id==='asgi-ready-to-client-over-budget'?'ASGI 就绪 → 客户端收到':item.problem?.description||'缺少区段定位证据';
    const candidateCount=candidatesFor(item).length;
    const ruleMark=journalFormalRule?journalFormalRule.assignment_key+' · '+item.rule:item.rule;
    const condition=timing?[ruleMark,item.model,'门槛 '+diagnosticMilliseconds(timing.limit)].filter(Boolean).join(' · '):ruleMark+' · '+item.scope;
    diagnosticTerms(card,'diagnostic-fields',[
      ['负载条件',condition],['异常',gap],['定位',problem],['影响',excess],
      ['候选方案',candidateCount?candidateCount+' 项待验证':options.length?options.length+' 条验证记录':item.problem?'暂无候选':'待定位后匹配'],
    ]);
    const actions=add(card,'div','');actions.className='diagnostic-card-actions';
    const toggle=add(actions,'button','查看证据');toggle.type='button';toggle.className='diagnostic-button';
    const capturePath=g.website?.capture_id?'?capture='+encodeURIComponent(g.website.capture_id):null;
    if(capturePath){
      const link=add(actions,'a','固定批次链接');link.className='diagnostic-link';
      link.href=capturePath+'#'+encodeURIComponent(card.id);
    }
    const detail=add(card,'div','');detail.className='diagnostic-detail';detail.id=card.id+'-detail';detail.hidden=true;
    toggle.setAttribute('aria-controls',detail.id);toggle.setAttribute('aria-expanded','false');
    function setOpen(open){
      detail.hidden=!open;toggle.setAttribute('aria-expanded',String(open));toggle.textContent=open?'收起证据':'查看证据';
    }
    toggle.onclick=()=>setOpen(detail.hidden);
    if(location.hash==='#'+encodeURIComponent(card.id)){
      setOpen(true);requestAnimationFrame(()=>card.scrollIntoView({block:'start',behavior:'instant'}));
    }
    diagnosticTerms(detail,'diagnostic-meta',[['适用范围',item.scope],['判定条件',item.criterion],
      ['运行读数',item.observation],['证据来源',diagnosticOrigin[item.origin]||item.origin]]);
    if(journalFormalRule)diagnosticTerms(detail,'diagnostic-meta',[
      ['正式清单',journalFormalRule.edition+' · '+journalFormalRule.sha256],
      ['正式事件',journalFormalRule.assignment_key+' · '+journalFormalRule.title],
      ['软件子型',journalFormalRule.subtype],
    ]);
    if(item.problem)add(detail,'p',item.problem.description);
    if(item.missing_evidence)add(detail,'p',item.missing_evidence);
    if(timing){
      const timeline=add(detail,'details','');add(timeline,'summary','时间线与计算');
      add(timeline,'p','客户端单调时钟 · '+item.clock_domain);
      const steps=add(timeline,'ol','');steps.className='diagnostic-timeline';
      const endpoints=[['客户端收到前一有效块',timing.left],['客户端收到后一有效块',timing.right]];
      if(Number.isSafeInteger(timing.ready))endpoints.push(['后一块在 ASGI 就绪',timing.ready]);
      for(const [label,value] of endpoints.sort((a,b)=>a[1]-b[1])){
        const step=add(steps,'li',label);add(step,'strong',value.toLocaleString('zh-CN')+' ns');
      }
      add(timeline,'p','接收间隔 = '+timing.right+' − '+timing.left+' = '+diagnosticMilliseconds(timing.gap)
        +'。门槛 '+diagnosticMilliseconds(timing.limit)+' 来自本批合同。');
      if(Number.isSafeInteger(timing.ready))add(timeline,'p','就绪后暴露间隔 = 后一块接收时刻 − max(前一块接收时刻, 后一块就绪时刻) = '
        +diagnosticMilliseconds(item.problem.exposed_ns)+'。');
    }
    const identity=add(detail,'details','');add(identity,'summary','请求、运行与 Batch');
    const evidenceRows=item.evidence.map(diagnosticExcerpt);
    const run=evidenceRows.find(row=>row?.attempt_id&&row.attempt_id===item.attempt_id)?.run_id;
    const requestFields=[['受影响对象',item.affected_object]];
    if(run)requestFields.push(['客户端运行 ID',run]);
    if(item.logical_request_id)requestFields.push(['逻辑请求',item.logical_request_id]);
    if(item.attempt_id)requestFields.push(['尝试 ID',item.attempt_id]);
    if(item.batch_id!=null)requestFields.push(['Batch',item.batch_id]);
    else requestFields.push(['Batch','本条判定无已关联的 Batch']);
    diagnosticTerms(identity,'diagnostic-meta',requestFields);
    const raw=add(detail,'details','');add(raw,'summary','原始记录与判定字段');
    const keys=new Set();
    for(const [label,refs] of [['判定原件',item.evidence],['区段定位原件',item.problem?.evidence||[]]]){
      const unique=refs.filter(ref=>{
        const key=ref.sha256+'@'+ref.locator;
        if(keys.has(key))return false;
        keys.add(key);return true;
      });
      if(unique.length)add(raw,'h4',label);
      for(const ref of unique)diagnosticEvidence(raw,ref);
    }
    const plans=add(detail,'details','');add(plans,'summary','候选方案与验证状态');
    diagnosticOptions(plans,options,item,reviewFor(item));
    if(candidateCount&&!firstPending){
      firstPending=plans;plans.id='first-pending-option';
      links.querySelector('a[href="#first-pending-option"]').onclick=()=>{
        setOpen(true);plans.open=true;
      };
    }
  }
}
renderDiagnosticOverview();

// Preserve main's continuous report and every original figure. Summaries are
// optional, read-only reviews bound to the selected bundle's content digest.
if(g.website?.dataset_review&&!g.website?.investigation){
  const review=g.website.dataset_review,root=$('dataset-findings');root.hidden=false;
  add(root,'h2','主要特征与规律');const scope=add(root,'p',review.scope);scope.className='summary-scope';
  if(review.unresolved)add(root,'p',review.unresolved);
  const cards=add(root,'div','');cards.className='finding-cards';
  for(const item of review.findings){const card=add(cards,'article','');card.className='finding-card';add(card,'h3',item.text);
    add(card,'small',({observed_pattern:'历史观测规律',association:'观测关联',hypothesis:'待验证解释'})[item.status]+' · '+(review.model?'AI复核':'已提交分析'));
    const details=add(card,'details','');add(details,'summary','依据、范围与验证参考');
    if(item.details){if(typeof item.details==='string')add(details,'p',item.details);else for(const [key,value] of Object.entries(item.details)){const labels={source_scope:'来源与范围',settings:'模型与系统设置',comparison:'对照',factor_condition:'因素与条件',behavior:'实际行为',absolute_effect:'绝对量',relative_effect:'相对量',independent_support:'独立支持',competing_explanations:'竞争解释',counterexamples:'反例与边界',evidence_level:'证据等级',decision:'构造或优化参考'};add(details,'p',(labels[key]||key)+'：'+value)}}
    for(const id of item.evidence_ids){add(details,'h4',id);add(details,'pre',JSON.stringify(review.evidence[id],null,2));}
    if(item.verification)add(details,'p',item.verification);
  }
  insertReportNav(root.id,'主要特征与规律',2);
}
function renderChartReadings(){
  const review=g.website?.dataset_review,record=review?.chart_reviews?.[g.website.capture_revision];
  for(const card of document.querySelectorAll('[data-chart-id]')){
    if(card.querySelector('.chart-reading'))continue;
    const id=card.dataset.chartId,row=record?.charts.find(r=>r.chart_id===id),reading=add(card,'div','');reading.className='chart-reading';
    card.id='chart-'+id.replace(':','-');const shortLabel=(id.startsWith('paper:')?'P':'D')+String(Number(id.split(':')[1])+1).padStart(2,'0');add(reading,'small','图 '+shortLabel+' · AI解读');
    if(!row){add(reading,'p','本图尚无对应的AI解读。');continue}
    add(reading,'p','图示：'+row.description);add(reading,'p','支持的观察：'+row.conclusion);add(reading,'p','解释边界：'+row.limitation);
    const detail=add(reading,'details','');add(detail,'summary','查看本图统计输入与AI提示词');detail.addEventListener('toggle',()=>{if(!detail.open||detail.dataset.loaded)return;detail.dataset.loaded='true';const input=record.evidence.find(r=>r.chart_id===id);add(detail,'pre',JSON.stringify(input,null,2));const stage=record.prompt_stages.find(p=>p.chart_ids.includes(id));if(stage){add(detail,'p','本图所在批次的实际AI提示词：');add(detail,'pre',JSON.stringify(stage.messages,null,2))}});
  }
  if(g.website?.investigation){renderInvestigationAI();return}
  const target=$('ai-analysis-result');target.replaceChildren();
  if(!review){add(target,'p','当前结果尚无AI分析。上方图表与原始证据仍可查看。');return}
  if(review.analysis_payload_sha256!==g.website.capture_revision){add(target,'p','上方简短结论来自整批材料复核；本份结果包尚无逐图分析及最终AI结果。');return}
  for(const finding of review.findings){add(target,'h3',finding.text);if(finding.chart_ids?.length){const refs=add(target,'p','图表依据：');for(const id of finding.chart_ids){const label=(id.startsWith('paper:')?'P':'D')+String(Number(id.split(':')[1])+1).padStart(2,'0');const link=add(refs,'a','图'+label+' ');link.href='#chart-'+id.replace(':','-')}}}
  if(review.unresolved)add(target,'p',review.unresolved);
  if(review.editorial_review){const audit=add(target,'details','');add(audit,'summary','原始AI回答与证据复核说明');for(const note of review.editorial_review.notes||[])add(audit,'p',note);if(review.raw_ai_output)add(audit,'pre',JSON.stringify(review.raw_ai_output,null,2))}
  if(review.analysis_prompt){$('prompt-preview').value=JSON.stringify(review.analysis_prompt,null,2);$('export-evidence').onclick=async()=>{try{await navigator.clipboard.writeText($('prompt-preview').value);$('prompt-status').textContent='已复制实际发送的AI提示词'}catch(error){$('prompt-preview').closest('details').open=true;$('prompt-status').textContent='请在提示词框中复制'}}}
}
renderChartReadings();
if($('batch-summary')){const detail=document.createElement('details');detail.className='coverage-summary';const title=document.createElement('summary');title.textContent='观测覆盖与连线说明';$('batch-summary').before(detail);detail.append(title,$('batch-summary'));}

function biTime(ns){return ns==null?'未知':Math.abs(ns)>=1e9?(ns/1e9).toFixed(3)+' s':(ns/1e6).toFixed(3)+' ms'}
function biState(state){return ({observed:'已发生',not_observed_in_checked_scope:'合格记录未命中',insufficient_evidence:'证据不足'})[state]||state}
async function biQuery(query){
  const id=g.website.investigation.report_id,response=await fetch('/api/investigation?'+new URLSearchParams({report:id,query:JSON.stringify(query)}));
  const result=await response.json();if(!response.ok)throw Error(result.error||'证据读取失败');return result;
}
function biTable(parent,headers,rows){const wrap=add(parent,'div','');wrap.style.overflowX='auto';const table=add(wrap,'table','');table.style.cssText='width:100%;font-size:12px;border-collapse:collapse';const head=add(table,'tr','');headers.forEach(h=>add(head,'th',h));for(const row of rows){const tr=add(table,'tr','');for(const cell of row){const td=add(tr,'td',String(cell??'未知'));td.style.cssText='padding:9px 7px;border-bottom:1px solid #e9eef5;vertical-align:top'}}return table}
function biRaw(parent,label,value){const d=add(parent,'details','');add(d,'summary',label);d.ontoggle=()=>{if(d.open&&!d.dataset.loaded){d.dataset.loaded='1';add(d,'pre',JSON.stringify(value,null,2))}};return d}
function biSubgraph(parent,graph){
  const drawing=svg('svg',{viewBox:'0 0 950 240','aria-label':'行为实例的条件、身份与后果子图'});drawing.style.minWidth='700px';const scroll=add(parent,'div','');scroll.className='svg-scroll';scroll.append(drawing);
  const positions={condition:[95,65],input:[95,175],work:[340,175],batch:[340,65],behavior:[590,65],cost:[825,120]};
  const known=new Map(graph.nodes.map(n=>[n.id,n]));
  const edgeLabels={estimated_time_overlap:'估计时间相交',native_request_step_batch_identity:'原生身份连接',same_request_measurements:'同请求计量',matched_work_comparison:'匹配输出工作量',matched_input_comparison:'相近输入参照'};
  for(const edge of graph.edges){const a=known.get(edge.source),b=known.get(edge.target);if(a.value==null||b.value==null||a.value==='unknown'||b.value==='unknown')continue;const [x,y]=positions[a.id],[xx,yy]=positions[b.id];const p=svg('path',{d:`M ${x} ${y} C ${x+75} ${y},${xx-75} ${yy},${xx} ${yy}`,fill:'none',stroke:edge.kind==='estimated_time_overlap'?'#b48951':'#5286ad','stroke-width':1.6});p.append(svg('title',{},edgeLabels[edge.kind]+'；不表示因果效应'));drawing.append(p)}
  for(const n of graph.nodes){const[x,y]=positions[n.id];drawing.append(svg('circle',{cx:x,cy:y,r:9,fill:colors[n.role]}));drawing.append(svg('text',{x,y:y+27,'text-anchor':'middle','font-size':12,fill:'#264762'},n.role+' · '+n.label));const v=['behavior','cost'].includes(n.id)?biTime(n.value):n.id==='batch'?String(n.value||'未知').slice(0,14):n.id==='condition'?(n.value==='recorded_window_overlap'?'与录制相交':n.value||'未知'):n.value;drawing.append(svg('text',{x,y:y+45,'text-anchor':'middle','font-size':11,fill:'#6a7e92'},String(v)))}
  add(parent,'p',graph.boundary).className='small-copy';
}
async function biOpenRequest(id,parent){
  parent.dataset.request=id;
  parent.replaceChildren();add(parent,'p','正在读取请求证据…');
  try{const request=await biQuery({action:'request',request_id:id});if(parent.dataset.request!==id)return;parent.replaceChildren();add(parent,'h4','请求 '+id);biTable(parent,['字段','值'],['input_tokens','output_tokens','decode_ns','client_wall_ns','behavior:native_output_gap','z:observation_mode'].filter(k=>request.readings[k]).map(k=>[({input_tokens:'输入token',output_tokens:'输出token',decode_ns:'Decode经过时间',client_wall_ns:'客户端经过时间','behavior:native_output_gap':'是否出现原生输出停顿','z:observation_mode':'录制相交条件'})[k],k.endsWith('_ns')?biTime(request.readings[k].value):k==='z:observation_mode'?(request.readings[k].value==='recorded_window_overlap'?'与录制窗口相交':request.readings[k].value==='outside_recorded_windows'?'在录制窗口外':'未知'):String(request.readings[k].value)]));add(parent,'p','来源：'+request.source+'；录制窗口：'+(request.recording_window_ids.join('、')||'无相交记录'));biRaw(parent,'测量ID、原生身份与事件时间线',request)}catch(error){parent.replaceChildren();add(parent,'p',error.message)}
}
async function biOpenCase(id,parent){
  parent.replaceChildren();add(parent,'p','正在读取行为实例…');
  try{
    parent.dataset.request=id;const c=await biQuery({action:'case',request_id:id});if(parent.dataset.request!==id)return;parent.replaceChildren();add(parent,'h4','请求 '+id);biSubgraph(parent,c.subgraph);
    add(parent,'h3','同一实例的工作量对照与后果');
    add(parent,'p',`本请求decode ${biTime(c.decode_ns)}；同来源、同配置、输出同为${c.output_tokens} token，输入容差±${c.input_tolerance_tokens} token的参照有${c.control_decode.n}条，中位${biTime(c.control_decode.median)}。差${biTime(c.difference_ns)}（${c.relative_difference==null?'未知':(100*c.relative_difference).toFixed(1)+'%'}）。`);
    add(parent,'p','这是事后探索性对照；不将差值认作录制、worker或设备造成的独占损失。').className='small-copy';
    const raw=add(parent,'details','');add(raw,'summary','核对原生输出端点、真实batch与worker原件');
    biTable(raw,['事件','调度步','时间/计数','原件位置'],c.raw_evidence.native_rows.map(e=>[({output_boundary:'输出边界',schedule_snapshot:'派发记录'})[e.kind]||e.kind,e.scheduler_step,e.output_timestamp_s??e.scheduled_tokens,e._source_file+':'+e._source_line]));
    biTable(raw,['rank','batch','方法墙钟（共享）'],c.raw_evidence.worker_rows.map(w=>[w.rank,w.worker_batch_id,biTime(w.native_method_wall_ns)]));
    biRaw(raw,'完整原件字段、端点核对和共享成本边界',c.raw_evidence);
    const toolbar=add(parent,'div','');toolbar.className='toolbar';const label=add(toolbar,'label','参照请求'),select=add(label,'select','');for(const key of c.control_ids)add(select,'option',key).value=key;
    const open=add(toolbar,'button','查看参照原件'),detail=add(parent,'div','');open.disabled=!c.control_ids.length;open.onclick=()=>biOpenRequest(select.value,detail);
  }catch(error){parent.replaceChildren();add(parent,'p',error.message)}
}
function renderInvestigationAI(){
  const r=g.website.investigation,root=$('ai-analysis-result');root.replaceChildren();
  if(!r.ai){add(root,'p','程序已完成行为与证据分析；本轮AI复核尚未运行。');$('prompt-preview').value='本轮尚无已执行的AI请求。';return}
  add(root,'p','本轮AI通过受控查询读取分组、反例或时间线，再形成解释。');
  if(r.ai.result)for(const item of (r.ai.reviewed_result||r.ai.result).conclusions||[]){add(root,'h3',item.text);const detail=add(root,'details','');add(detail,'summary','范围、对照、后果、反例与验证建议');const labels={source_scope:'来源与负载范围',settings:'模型与系统设置',comparison:'对照',factor_condition:'因素与作用条件',behavior:'实际行为',absolute_effect:'后果绝对量',relative_effect:'后果相对量',independent_support:'独立支持',competing_explanations:'竞争解释',counterexamples:'反例与不适用范围',evidence_level:'证据程度',decision:'构造或优化参考'};biTable(detail,['项目','依据'],Object.entries(item.details||{}).map(([key,value])=>[labels[key]||key,value]));add(detail,'h4','建议如何验证（尚未执行）');add(detail,'p',item.verification);biRaw(detail,'结论引用的证据身份',item.evidence_ids)}
  if(r.ai.editorial_review){add(root,'p','人工与程序复核：'+r.ai.editorial_review.note);biRaw(root,'保留的AI原始结果与修订记录',{original:r.ai.result,review:r.ai.editorial_review})}
  add(root,'p','数值核对：'+(r.ai.factcheck?.passed?'与程序事实一致':'尚未通过')+'；观察性解释不等同于因素干预验证。');
  if(r.ai.result?.unresolved)add(root,'p',r.ai.result.unresolved);
  biRaw(root,'AI请求的查询及其实际返回',r.ai.tool_trace);biRaw(root,'数值核对明细',r.ai.factcheck);
  $('prompt-preview').value=JSON.stringify(r.ai.final_messages,null,2);
  $('export-evidence').onclick=async()=>{try{await navigator.clipboard.writeText($('prompt-preview').value);$('prompt-status').textContent='已复制本轮实际AI提示词与查询上下文'}catch(error){$('prompt-preview').closest('details').open=true;$('prompt-status').textContent='请在提示词框复制'}};
}
function renderInvestigation(){
  const r=g.website?.investigation;if(!r)return;const root=$('behavior-investigation');root.hidden=false;
  add(root,'h2','本批行为与负载形成');add(root,'p',`${r.scope.requests}条请求；${r.scope.recording_windows}个录制窗口、${r.scope.rank_records}个rank记录；新增独立验证运行为0。`).className='small-copy';
  for(const result of (r.ai?.reviewed_result||r.ai?.result)?.conclusions||r.results)add(root,'h3',result.text);
  add(root,'p',r.unresolved);
  const normal=add(root,'details','');add(normal,'summary',`正常执行模式：${r.normal.matched}/${r.normal.checked_records}个合格batch为单请求成员`);add(normal,'p',r.normal.definition+'；同一batch的多个rank不重复计数。');biRaw(normal,'batch身份与原始事件示例',r.normal.examples);
  const checks=add(root,'details','');add(checks,'summary','行为判据、命中及证据缺口');
  add(checks,'p','原生输出停顿判据：'+r.event_rule.definition+'。合格请求'+r.event_rule.checked+'条，命中'+r.event_rule.matched+'条，缺少合格序列'+r.event_rule.unknown+'条。');
  const names={chunked_prefill_step:'分块prefill',repeated_preemption_resume:'完整抢占恢复',preemption_token_replay:'抢占后重算',scheduler_budget_deferral:'预算未派发分支',prefix_lookup_admission_gap:'前缀查找与接纳缺口',kv_completion_gate_wait:'KV就绪等待',speculative_unaccepted_drafts:'未接受草稿',engine_window_preemption:'引擎窗口抢占',kv_allocation_denied:'已采等待检查中的KV分配拒绝',mixed_prefill_decode_batch:'同batch含不同请求的prefill与decode'};
  biTable(checks,['已实现的窄判据','范围记录','合格检查','命中','状态'],r.checks.map(c=>[names[c.id]||c.id,c.scope_records,c.checked_records,c.matched,biState(c.state)]));add(checks,'p',`清单共${r.catalog_count}项；上表只检查已实现且本批有证据的窄判据，不表示完整覆盖全部清单行为。`);
  for(const b of r.behavior_analyses||[])if(b.state==='observed'){const open=add(checks,'button','查看'+(names[b.id]||b.id)+'的行为子图与条件对照');open.onclick=async()=>{try{biRaw(checks,'行为原件、子图与条件组合',await biQuery({action:'behavior',behavior_id:b.id})).open=true}catch(error){add(checks,'p',error.message)}}}
  add(root,'h3','停顿出现在哪些条件下');biTable(root,['来源','录制相交：行为/请求','窗口外：行为/请求','发生率差'],r.subgroups.map(s=>[s.source,s.exposed.behaviors+'/'+s.exposed.n,s.outside.behaviors+'/'+s.outside.n,s.rate_difference==null?'不可比较':(100*s.rate_difference).toFixed(2)+'个百分点']));
  add(root,'p','录制相交由事后请求区间计算；长请求本来就更容易相交，不能把相交当作已确认的前置原因。').className='small-copy';
  const toolbar=add(root,'div','');toolbar.className='toolbar';const label=add(toolbar,'label','查看真实行为实例'),choice=add(label,'select','');choice.id='investigation-case';for(const c of r.cases)add(choice,'option',c.source+' · 停顿'+biTime(c.gap_ns)+' · '+c.id.slice(0,8)).value=c.id;
  const detail=add(root,'div','');detail.id='investigation-case-detail';choice.onchange=()=>biOpenCase(choice.value,detail);if(r.cases.length)biOpenCase(choice.value,detail);
  const counter=add(root,'details','');add(counter,'summary',`反例：相交但未停顿${r.counterexamples.exposed_without_gap.length}条；窗口外仍有较大工作量残差${r.counterexamples.unexposed_positive_residual_above_1s.length}条`);
  const counterDetail=add(counter,'div','');for(const id of r.counterexamples.exposed_without_gap){const button=add(counter,'button','相交但未停顿 · '+id.slice(0,8));button.onclick=()=>biOpenRequest(id,counterDetail)}
  for(const row of r.counterexamples.unexposed_positive_residual_above_1s){const button=add(counter,'button','窗口外残差 · '+row.id.slice(0,8));button.onclick=()=>biOpenRequest(row.id,counterDetail)}
  const explore=add(root,'details','');add(explore,'summary','条件组合搜索：探索规则与留出边界');for(const f of r.conditions){add(explore,'p',f.conditions.map(c=>c.label+' '+c.operator+' '+c.value).join('，')+'：'+f.contrast.selected.occurrences+'/'+f.contrast.selected.n+' 对 '+f.contrast.complement.occurrences+'/'+f.contrast.complement.n+'；'+(f.validation_state.startsWith('insufficient')?'独立支持不足，未确认':f.validation_state));const button=add(explore,'button','查看这组对照与原件');button.onclick=async()=>{try{biRaw(explore,'分组与实例',await biQuery({action:'condition',condition_id:f.id})).open=true}catch(error){add(explore,'p',error.message)}}}
  const baseline=add(root,'details','');add(baseline,'summary','比原有工作量分组多回答了什么');for(const text of r.baseline_comparison.added_by_behavior_path)add(baseline,'p',text);if(r.prototype_comparison)add(baseline,'p','停顿定位算法复用旧原型，案例与旧审计相同；本轮不把这些案例称为新增科学发现。');biRaw(baseline,'main直接分组的同批实际计算',r.baseline_comparison.main_direct_groups);
  const nav=document.querySelector('.sidebar nav'),link=document.createElement('a');link.href='#behavior-investigation';add(link,'b','02');link.append(document.createTextNode('行为与因素分析'));nav.insertBefore(link,nav.children[1]);navigation.splice(1,0,link);navigation.forEach((item,i)=>{const b=item.querySelector('b');if(b)b.textContent=String(i+1).padStart(2,'0')});
}
renderInvestigation();

}
