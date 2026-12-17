import { describe, it, expect } from 'vitest'
import {
  appUiReducer,
  initialAppUiState,
  quickChannelReducer,
  initialQuickChannelState,
} from '../lib/appUi'
import type { UIMessage } from '../types'

const msg = { id: 'r1', type: 'report', content: '' } as UIMessage

describe('appUiReducer：App 壳层抽屉/面板/面板/设置焦点状态机', () => {
  it('打开/关闭抽屉与报告侧面板', () => {
    let state = initialAppUiState()
    state = appUiReducer(state, { type: 'openDrawer', message: msg })
    expect(state.drawerMessage).toBe(msg)
    state = appUiReducer(state, { type: 'openPanel', message: msg })
    expect(state.panelMessage).toBe(msg)
    state = appUiReducer(state, { type: 'closeDrawer' })
    expect(state.drawerMessage).toBeNull()
    expect(state.panelMessage).toBe(msg)
    state = appUiReducer(state, { type: 'closePanel' })
    expect(state.panelMessage).toBeNull()
  })

  it('命令面板开合与设置焦点切换', () => {
    let state = initialAppUiState()
    state = appUiReducer(state, { type: 'openPalette' })
    expect(state.paletteOpen).toBe(true)
    state = appUiReducer(state, { type: 'focusSettings', module: 'eval-ops' })
    expect(state.settingsFocus).toBe('eval-ops')
    state = appUiReducer(state, { type: 'focusSettings', module: undefined })
    expect(state.settingsFocus).toBeUndefined()
    state = appUiReducer(state, { type: 'closePalette' })
    expect(state.paletteOpen).toBe(false)
  })

  it('会话切换清空抽屉与面板，保留命令面板/设置焦点原状态', () => {
    let state = appUiReducer(initialAppUiState(), { type: 'openDrawer', message: msg })
    state = appUiReducer(state, { type: 'openPanel', message: msg })
    state = appUiReducer(state, { type: 'openPalette' })
    state = appUiReducer(state, { type: 'focusSettings', module: 'llm' })
    state = appUiReducer(state, { type: 'sessionChanged' })
    expect(state.drawerMessage).toBeNull()
    expect(state.panelMessage).toBeNull()
    expect(state.paletteOpen).toBe(true)
    expect(state.settingsFocus).toBe('llm')
  })
})

describe('quickChannelReducer：AG-UI quick 通道状态机', () => {
  it('排队首条消息同时进入 active；消费后清 pending 保留 active', () => {
    let state = initialQuickChannelState()
    state = quickChannelReducer(state, { type: 'queueMessage', message: '你好' })
    expect(state.active).toBe(true)
    expect(state.pendingMessage).toBe('你好')
    state = quickChannelReducer(state, { type: 'consumePending' })
    expect(state.active).toBe(true)
    expect(state.pendingMessage).toBeNull()
  })

  it('reset 递增 epoch 并清空 active/running/pending', () => {
    let state = initialQuickChannelState()
    state = quickChannelReducer(state, { type: 'queueMessage', message: 'm' })
    state = quickChannelReducer(state, { type: 'setRunning', running: true })
    state = quickChannelReducer(state, { type: 'reset' })
    expect(state).toEqual({ active: false, running: false, pendingMessage: null, epoch: 1 })
    expect(state.epoch).toBe(1)
    state = quickChannelReducer(state, { type: 'reset' })
    expect(state.epoch).toBe(2)
  })

  it('activate / setRunning 幂等且不丢 pending', () => {
    let state = initialQuickChannelState()
    state = quickChannelReducer(state, { type: 'queueMessage', message: 'm' })
    const sm = state
    expect(quickChannelReducer(state, { type: 'activate' })).toBe(state)
    expect(quickChannelReducer(state, { type: 'setRunning', running: false })).toBe(sm)
    state = quickChannelReducer(state, { type: 'setRunning', running: true })
    expect(state.running).toBe(true)
    expect(state.pendingMessage).toBe('m')
  })
})
