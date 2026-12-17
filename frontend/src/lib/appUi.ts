/**
 * App 壳层 UI 状态机（纯 reducer）：覆盖报告抽屉/侧面板/命令面板/设置焦点，
 * 以及 AG-UI quick 通道（active/running/pending/epoch）。
 *
 * 规则集中在此处，App 只派发事件；便于单测会话切换清抽屉、quick 通道重置等规则。
 */
import type { UIMessage } from '../types'
import type { ModuleId } from '../pages/settings/SettingsCenterPage'

export interface AppUiState {
  drawerMessage: UIMessage | null
  panelMessage: UIMessage | null
  paletteOpen: boolean
  settingsFocus: ModuleId | undefined
}

export function initialAppUiState(): AppUiState {
  return {
    drawerMessage: null,
    panelMessage: null,
    paletteOpen: false,
    settingsFocus: undefined,
  }
}

export type AppUiAction =
  | { type: 'openDrawer'; message: UIMessage }
  | { type: 'closeDrawer' }
  | { type: 'openPanel'; message: UIMessage }
  | { type: 'closePanel' }
  | { type: 'openPalette' }
  | { type: 'closePalette' }
  | { type: 'focusSettings'; module: ModuleId | undefined }
  | { type: 'sessionChanged' }

export function appUiReducer(state: AppUiState, action: AppUiAction): AppUiState {
  switch (action.type) {
    case 'openDrawer':
      return { ...state, drawerMessage: action.message }
    case 'closeDrawer':
      return { ...state, drawerMessage: null }
    case 'openPanel':
      return { ...state, panelMessage: action.message }
    case 'closePanel':
      return { ...state, panelMessage: null }
    case 'openPalette':
      return { ...state, paletteOpen: true }
    case 'closePalette':
      return { ...state, paletteOpen: false }
    case 'focusSettings':
      return { ...state, settingsFocus: action.module }
    case 'sessionChanged':
      // 切换会话时关闭抽屉与侧面板（跨会话不串内容；命令面板/设置焦点保持原语义）
      return { ...state, drawerMessage: null, panelMessage: null }
  }
}

export interface QuickChannelState {
  active: boolean
  running: boolean
  pendingMessage: string | null
  epoch: number
}

export function initialQuickChannelState(): QuickChannelState {
  return { active: false, running: false, pendingMessage: null, epoch: 0 }
}

export type QuickChannelAction =
  | { type: 'reset' }
  | { type: 'activate' }
  | { type: 'setRunning'; running: boolean }
  | { type: 'queueMessage'; message: string }
  | { type: 'consumePending' }

export function quickChannelReducer(
  state: QuickChannelState,
  action: QuickChannelAction
): QuickChannelState {
  switch (action.type) {
    case 'reset':
      // 会话切换/新建：epoch+1 重挂载 Thread，清空 quick 视图与排队消息
      return {
        active: false,
        running: false,
        pendingMessage: null,
        epoch: state.epoch + 1,
      }
    case 'activate':
      return state.active ? state : { ...state, active: true }
    case 'setRunning':
      return state.running === action.running ? state : { ...state, running: action.running }
    case 'queueMessage':
      return { ...state, active: true, pendingMessage: action.message }
    case 'consumePending':
      return state.pendingMessage === null ? state : { ...state, pendingMessage: null }
  }
}
