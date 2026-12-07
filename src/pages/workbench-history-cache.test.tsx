// @vitest-environment jsdom
import {cleanup,render,screen,fireEvent} from '@testing-library/react';
import {afterEach,describe,expect,it,vi} from 'vitest';
import Conversation,{type WorkbenchAgentConversationProps} from './WorkbenchAgentConversation';
import {agentWorkspaceReducer as reduce,createInitialAgentWorkspaceState} from './workbench-agent-state';
import type {AgentMessage,AgentSSEEvent,AgentSSEEventType} from './workbench-agent-contracts';
const stamp='2026-12-05T00:00:00Z';
const msg=(patch:Partial<AgentMessage>={}):AgentMessage=>({messageId:'m1',sessionId:'s1',turnId:'old',role:'assistant',body:'Original body',sourceRefs:[],createdAt:stamp,...patch});
function initial(messages:AgentMessage[]=[msg()]){return {...createInitialAgentWorkspaceState(),activeProjectId:'p1',activeSessionId:'s1',sessionDetail:{sessionId:'s1',studyId:'p1',title:'Audit conversation',memoryMode:'confirm_first' as const,createdAt:stamp,messages}};}
function props(state:ReturnType<typeof initial>):WorkbenchAgentConversationProps {const noop=()=>{};return {state,knowledgeCount:3,onOpenReport:vi.fn(),onToggleReader:noop,onExample:noop,onAvailableSources:noop,onRenameTitle:async()=>{},onToggleDrawer:noop,onRefresh:noop,onRefreshFailure:noop,onRetrySupersede:noop,onRetryUncertainTurn:noop,onPrepareResearch:noop,onConfirmResearch:noop,onRejectResearch:noop,onRefreshResearch:noop,onStartResearch:noop,memoryProposalProps:()=>{throw Error('No memory proposal expected');}};}
afterEach(cleanup);
describe('historical message cache updates',()=>{
 it('replaces same-id body and citations after authoritative refetch, then removes redacted body and references',()=>{
  let state=initial([msg({citations:[{title:'Old citation',reportId:'r1'}],references:[{id:'ref1',kind:'report',label:'Old reference',reportId:'r1'}]})]);const p=props(state);const view=render(<Conversation {...p}/>);
  expect(screen.getByText('Original body')).toBeTruthy();
  const replacement=msg({body:'Revised server body',citations:[{title:'New citation',reportId:'r2',sectionId:'/sections/1'}],references:[{id:'ref2',kind:'report',label:'New reference',reportId:'r2'}]});
  state=reduce(state,{type:'PATCH',patch:{sessionDetail:{...state.sessionDetail!,messages:[replacement]}}}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);
  expect(screen.queryByText('Original body')).toBeNull();expect(screen.getByText('Revised server body')).toBeTruthy();expect(screen.queryByText('Old citation')).toBeNull();fireEvent.click(screen.getByText('New citation'));expect(p.onOpenReport).toHaveBeenLastCalledWith('r2','/sections/1');
  state=reduce(state,{type:'PATCH',patch:{sessionDetail:{...state.sessionDetail!,messages:[{...replacement,sourceRedacted:true}]}}}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);
  expect(screen.queryByText('Revised server body')).toBeNull();expect(screen.queryByText('New citation')).toBeNull();expect(screen.queryByText('New reference')).toBeNull();expect(screen.getByText(/正文已隐藏/)).toBeTruthy();
 });
 it('appends one user and one terminal answer while replayed terminal events do not duplicate history',()=>{
  let state=initial();const p=props(state);const view=render(<Conversation {...p}/>);const original=state.sessionDetail!.messages;Object.freeze(original);Object.freeze(original[0]);
  state=reduce(state,{type:'TURN_START',turn:{turnId:'t2',sessionId:'s1',state:'running',eventsUrl:'/events'},userMessage:msg({messageId:'u2',turnId:'t2',role:'user',body:'New user message'})}) as typeof state;
  view.rerender(<Conversation {...p} state={state}/>);expect(screen.getAllByText('New user message')).toHaveLength(1);
  const event=(event:AgentSSEEventType,payload:unknown,seq:number)=>({v:1,id:`t2:${seq}`,turnId:'t2',seq,at:stamp,event,payload}) as AgentSSEEvent;
  state=reduce(state,{type:'SSE_EVENT',event:event('message.delta',{messageId:'a2',text:'Stream answer'},1)}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);expect(screen.getAllByText('Stream answer')).toHaveLength(1);
  const done=event('turn.completed',{status:'completed',settlementState:'settled'},2);state=reduce(state,{type:'SSE_EVENT',event:done}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);
  expect(document.querySelector('.wb-agent-messages')?.textContent).toContain('Stream answer');expect(screen.getAllByText('Stream answer')).toHaveLength(1);expect(state.sessionDetail!.messages).not.toBe(original);
  state=reduce(state,{type:'SSE_EVENT',event:done}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);expect(screen.getAllByText('Stream answer')).toHaveLength(1);expect(state.sessionDetail!.messages).toHaveLength(3);
 });
 it('clears cached private history on context switch and reset, and renders revised history on return',()=>{
  let state=initial();const p=props(state);const view=render(<Conversation {...p}/>);
  state=reduce(state,{type:'SELECT_SESSION',projectId:'p2',sessionId:'s2'}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);expect(screen.queryByText('Original body')).toBeNull();
  state=reduce(state,{type:'PATCH',patch:{sessionDetail:{...initial().sessionDetail!,sessionId:'s2',studyId:'p2',messages:[msg({messageId:'m2',sessionId:'s2',body:'Second context'})]}}}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);expect(screen.getByText('Second context')).toBeTruthy();
  state=reduce(state,{type:'RESET_ALL'}) as typeof state;view.rerender(<Conversation {...p} state={state}/>);expect(screen.queryByText('Second context')).toBeNull();
 });
 it('does not keep an obsolete citation callback when the caller changes it',()=>{
  const state=initial([msg({citations:[{reportId:'r2',title:'History report'}]})]);const p=props(state);const view=render(<Conversation {...p}/>);const next=vi.fn();view.rerender(<Conversation {...p} onOpenReport={next}/>);fireEvent.click(screen.getByText('History report'));expect(next).toHaveBeenCalledWith('r2',undefined);expect(p.onOpenReport).not.toHaveBeenCalled();
 });
});
