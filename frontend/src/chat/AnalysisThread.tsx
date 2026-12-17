// adopt-assistant-ui-chat Task 2.3/3.1/3.2/4.1：深度分析通道 assistant-ui Thread。
//
// 架构（design.md 决策 2/3/4）：
// - streamStore 仍是 SSE 归约/续传/重建的唯一事实源；本组件经
//   useExternalStoreRuntime 把 UIMessage[]（经 adapter 翻译）接入 assistant-ui，
//   onNew/onCancel 桥接回 App 的 startAnalysis/stopGeneration——后端协议零改动。
// - 消息渲染全部由 assistant-ui 消息部件承载：
//   reasoning → 思考折叠卡（ThinkingBanner）；tool-call → 工具调用卡（ToolCallBanner）；
//   data-search → 搜索横幅；data-pipeline/report/system/error → 项目独有部件
//   （PipelineCard/ReportCard 原样挂载，ECharts/导出能力不丢）。
// - Viewport autoScroll 提供流式跟随/上翻暂停/回底恢复；中断由 onCancel 桥接
//   store.cancel，已生成内容保留在 streamStore（中断保留语义）。
//
// 测试 DOM 契约（既有测试无修改通过）：chat 消息容器 data-testid="stream-output"
// （含思考/工具横幅与正文）；流式光标 data-testid="stream-status"。
import { useState, type ReactNode } from 'react'
import {
  AssistantRuntimeProvider,
  MessagePrimitive,
  ThreadPrimitive,
  useAuiState,
  useExternalStoreRuntime,
  type AppendMessage,
  type DataMessagePartComponent,
  type ReasoningMessagePartComponent,
  type TextMessagePartComponent,
  type ToolCallMessagePartComponent,
} from '@assistant-ui/react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { DATA_PART, translateMessage } from './adapter'
import type { UIMessage } from '../types'
import { PipelineCard, ReportCard, ThinkingBanner, ToolCallBanner } from '../App'
import { extractThinkingTitle } from '../lib/agentEvents'
import { SearchBanner } from '../SearchBanner'
import { timelineToolCallToEntry } from '../timeline'

// AppendMessage → 纯文本（Composer 提交内容；本项目无附件/多模态）
export function extractComposerText(message: AppendMessage): string {
  return message.content
    .filter((c): c is Extract<typeof c, { type: 'text' }> => c.type === 'text')
    .map((c) => c.text)
    .join('')
}

// ── 消息头像（chat/system/error 消息共用，与原 MessageRenderer 视觉一致）──
function AssistantAvatar({ bg }: { bg?: string }) {
  return (
    <div
      data-testid="assistant-avatar"
      className="w-7 h-7 rounded-lg flex items-center justify-center flex-shrink-0 mt-1"
      style={{ background: bg ?? 'var(--bg-brand)' }}
    >
      <i className={`fas ${bg ? 'fa-exclamation' : 'fa-robot'} text-white text-xs`}></i>
    </div>
  )
}

// ── 部件组件 ──

// 正文 Markdown（与原 chat response 同款 remark-gfm 配置）；流式 running 时跟随光标
const MarkdownText: TextMessagePartComponent = ({ text, status }) => (
  <div className={`prose prose-sm max-w-none px-1 py-1 response-streaming ${status?.type === 'running' ? 'is-streaming' : ''}`}>
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        a: ({ href, children }) => (
          <a href={href} target="_blank" rel="noopener noreferrer" className="hover:underline" style={{ color: 'var(--bg-brand)' }}>
            {children}
          </a>
        ),
      }}
    >
      {text}
    </ReactMarkdown>
    {status?.type === 'running' && (
      <span data-testid="stream-status" className="streaming-cursor">
        <span className="block w-3 h-3 rounded-full border-2 border-t-transparent animate-spin" style={{ borderColor: 'var(--bg-brand)' }}></span>
      </span>
    )}
  </div>
)

// 思考折叠卡：流式中"思考中"自动展开，完成后收起、可展开（ThinkingBanner 内建语义）
const ReasoningCard: ReasoningMessagePartComponent = ({ text, status }) => (
  <ThinkingBanner
    content={text}
    streaming={status?.type === 'running'}
    title={extractThinkingTitle(text)}
  />
)

// 工具调用卡：loading（执行中）/ 完成（结果摘要）；loading 语义经 artifact.done 传递
const ToolCallCard: ToolCallMessagePartComponent = (props) => {
  const done = (props.artifact as { done?: boolean } | undefined)?.done === true
  const entry = timelineToolCallToEntry({
    type: 'tool_call',
    name: props.toolName,
    args: props.argsText ?? '',
    result: typeof props.result === 'string' ? props.result : props.result != null ? String(props.result) : undefined,
    done,
  })
  return <ToolCallBanner toolCalls={[entry]} streaming={!done} />
}

// 搜索横幅（search_* 事件 → data-search 部件）
const SearchPart: DataMessagePartComponent = ({ data }) => {
  const d = data as { status: 'searching' | 'done' | 'error'; query?: string; results?: Array<{ title: string; url: string; content: string }> }
  return <SearchBanner status={d.status} query={d.query} results={d.results} />
}

// 项目独有部件（Task 4.1）：管线时间线 / 报告（含 ECharts、导出 filePaths）。
// 报告卡挂 onOpenPanel：摘要卡「打开报告」→ App 打开右侧面板（add-report-side-panel）
const PipelinePart: DataMessagePartComponent = ({ data }) => <PipelineCard msg={data as UIMessage} />
const ReportPart: DataMessagePartComponent = ({ data }) => (
  <ReportCard msg={data as UIMessage} onOpenPanel={(m) => openReportHandler?.(m)} />
)

// system / error 消息（原 MessageRenderer 对应分支的视觉迁移）
const SystemPart: DataMessagePartComponent = ({ data }) => (
  <div className="msg-system rounded-xl rounded-tl-sm px-5 py-3 flex-1">
    <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--status-success-default)' }}>
      <i className="fas fa-check-circle"></i>
      <span>{(data as { content: string }).content}</span>
    </div>
  </div>
)

const ErrorPart: DataMessagePartComponent = ({ data }) => (
  <div className="msg-system rounded-xl rounded-tl-sm px-5 py-3 flex-1">
    <p className="text-sm" style={{ color: 'var(--status-error-default)' }}>
      {(data as { content: string }).content}
    </p>
  </div>
)

// 部件渲染映射（chat 消息：横幅 + 正文；其余：data 部件承载整卡）
const chatPartsComponents = {
  Text: MarkdownText,
  Reasoning: ReasoningCard,
  tools: { Fallback: ToolCallCard },
  data: { by_name: { [DATA_PART.search.slice(5)]: SearchPart } },
}

const dataPartsComponents = {
  data: {
    by_name: {
      [DATA_PART.pipeline.slice(5)]: PipelinePart,
      [DATA_PART.report.slice(5)]: ReportPart,
      [DATA_PART.system.slice(5)]: SystemPart,
      [DATA_PART.error.slice(5)]: ErrorPart,
    },
  },
}

// ── 消息容器 ──

const UserMessage = () => (
  <div className="flex justify-end animate-slide-in">
    <div className="max-w-[85%] md:max-w-[75%]">
      <div data-testid="history-user-message" className="msg-user rounded-2xl rounded-tr-sm px-5 py-3 text-sm leading-relaxed" style={{ color: 'var(--text-onbrand)' }}>
        <MessagePrimitive.Parts components={{ Text: ({ text }) => <span>{text}</span> }} />
      </div>
    </div>
  </div>
)

// 消息操作条（复制/重试/点赞/点踩）——小图标 + aria-label（项目图标库 FontAwesome）。
// 只在 hover 且非流式时存在：悬浮（absolute）于消息底部间隙内，不占用布局高度——
// 既消除此前「固定 h-7 恒渲染占位在横幅间形成间隙」的缺陷，又不引入 hover 布局位移。
// 重试只出现在最后一段 agent 输出下(showRetry);点赞/点踩经 feedbackHandler
// 桥上报(add-user-feedback),本地 toggle 语义保留。
export function MessageActions({
  text,
  onRegenerate,
  visible,
  showRetry,
  onFeedback,
}: {
  text: string
  onRegenerate: () => void
  visible: boolean
  showRetry: boolean
  /** 点赞/点踩上报（缺省走 feedbackHandler 桥，由 ThreadMessages 注入） */
  onFeedback?: (value: 'like' | 'dislike') => void
}) {
  const [copied, setCopied] = useState(false)
  const [feedback, setFeedback] = useState<'like' | 'dislike' | null>(null)
  const toggleFeedback = (k: 'like' | 'dislike') => {
    const next = feedback === k ? null : k
    setFeedback(next)
    if (next) (onFeedback ?? feedbackHandler)?.(next)
  }
  const activeCls = (k: 'like' | 'dislike') =>
    feedback === k ? { color: 'var(--bg-brand)', background: 'var(--bg-brand-popup)' } : undefined
  if (!visible) return null
  return (
    <div className="absolute left-0 top-full z-10 flex items-center gap-1 h-6" data-testid="message-actions">
      <>
        <button
            aria-label={copied ? '已复制' : '复制'}
            title="复制"
            onClick={() => {
              void navigator.clipboard?.writeText(text).then(() => {
                setCopied(true)
                setTimeout(() => setCopied(false), 1500)
              }).catch(() => {})
            }}
            className="flex items-center justify-center size-6 rounded-md transition-colors"
            style={{ color: 'var(--text-tertiary)' }}
          >
            <i className={`fas ${copied ? 'fa-check' : 'fa-copy'} text-[10px]`}></i>
          </button>
          {showRetry && (
            <button
              aria-label="重试"
              title="重试"
              onClick={onRegenerate}
              className="flex items-center justify-center size-6 rounded-md transition-colors"
              style={{ color: 'var(--text-tertiary)' }}
            >
              <i className="fas fa-redo text-[10px]"></i>
            </button>
          )}
          <button
            aria-label="点赞"
            title="点赞"
            onClick={() => toggleFeedback('like')}
            className="flex items-center justify-center size-6 rounded-md transition-colors"
            style={{ color: 'var(--text-tertiary)', ...activeCls('like') }}
          >
            <i className="fas fa-thumbs-up text-[10px]"></i>
          </button>
          <button
            aria-label="点踩"
            title="点踩"
            onClick={() => toggleFeedback('dislike')}
            className="flex items-center justify-center size-6 rounded-md transition-colors"
            style={{ color: 'var(--text-tertiary)', ...activeCls('dislike') }}
          >
            <i className="fas fa-thumbs-down text-[10px]"></i>
          </button>
      </>
    </div>
  )
}

// 模块级桥:App 提供点赞/点踩上报(add-user-feedback),MessageActions 调用
let feedbackHandler: ((value: 'like' | 'dislike') => void) | null = null

// 判断指定消息是否为线程中最后一条 assistant 消息（重试按钮只出现在最后一段 agent 输出下）
export function isLastAssistantMessageId(
  messages: { role: string; id: string }[],
  messageId: string,
): boolean {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === 'assistant') return messages[i].id === messageId
  }
  return false
}

// 模块级桥：App 的重新生成回调（ThreadMessages 渲染时更新，AssistantMessage 读取）
let regenerateHandler: ((messageId: string) => void) | null = null

// 模块级桥：App 的「打开报告」回调（摘要卡 → 右侧面板，add-report-side-panel）
let openReportHandler: ((msg: UIMessage) => void) | null = null

const AssistantMessage = () => {
  // 消息形态标记（adapter metadata.custom.kind）
  const kind = useAuiState((s) => s.message.metadata?.custom?.kind as string | undefined)
  const messageId = useAuiState((s) => s.message.id)
  const isRunning = useAuiState((s) => s.thread.isRunning)
  const messageText = useAuiState((s) => {
    const c = s.message.content
    return Array.isArray(c) ? c.map((p) => (p.type === 'text' ? p.text : '')).join('') : ''
  })
  // 重试只出现在最后一段 agent 输出下
  const isLastAssistant = useAuiState((s) =>
    isLastAssistantMessageId(
      s.thread.messages.map((m) => ({ role: m.role, id: m.id })),
      messageId,
    ),
  )
  const [hovered, setHovered] = useState(false)
  if (kind === 'chat') {
    // chat 消息容器：思考/工具横幅与正文同容器（stream-output 测试契约）
    return (
      <div
        className="flex justify-start animate-slide-in"
        data-testid="stream-output"
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
      >
        <div className="max-w-[95%] md:max-w-[90%] w-full">
          <div className="flex items-start gap-3">
            <AssistantAvatar />
            <div className="flex-1 min-w-0 text-sm relative" style={{ color: 'var(--text-secondary)' }}>
              <MessagePrimitive.Parts components={chatPartsComponents} />
              {/* 操作条：仅 hover 且非流式时悬浮挂载（absolute 于底部间隙内，不占布局高度） */}
              <MessageActions
                text={messageText}
                onRegenerate={() => regenerateHandler?.(messageId)}
                visible={hovered && !isRunning}
                showRetry={isLastAssistant && !isRunning}
              />
            </div>
          </div>
        </div>
      </div>
    )
  }
  // pipeline/report/system/error：整卡由 data 部件组件承载
  const errorKind = kind === 'error'
  // pipeline/report 卡片自带头像行（PipelineCard/ReportCard 内部渲染头像），
  // 外层不再重复渲染，避免整行并列两个机器人头像。
  const selfAvatarCarrier = kind === 'pipeline' || kind === 'report'
  return (
    <div className="flex justify-start animate-slide-in" data-testid={errorKind ? 'stream-error' : undefined}>
      <div className="max-w-[95%] md:max-w-[90%] w-full">
        <div className="flex items-start gap-3">
          {!selfAvatarCarrier && <AssistantAvatar bg={errorKind ? 'var(--status-error-default)' : undefined} />}
          <MessagePrimitive.Parts components={dataPartsComponents} />
        </div>
      </div>
    </div>
  )
}

// ── 对外组件 ──

export interface AnalysisRuntimeProviderProps {
  /** streamStore 当前会话消息（唯一事实源） */
  messages: UIMessage[]
  /** 运行中（流式/连接/恢复/quick run）——驱动 Composer 发送↔停止切换 */
  isRunning: boolean
  /** Composer 提交（App 内按 mode 分发 quick/deep，各自守卫+toast 语义不变） */
  onSubmit: (text: string) => void
  /** 停止按钮（Composer Cancel + 独立停止按钮共用） */
  onCancel: () => void
  children: ReactNode
}

// Runtime Provider：把 streamStore 状态接入 assistant-ui（ExternalStore 模式）。
// 输入区（Composer）与消息区（ThreadMessages）都渲染在其内部以获得 runtime 上下文。
export function AnalysisRuntimeProvider({ messages, isRunning, onSubmit, onCancel, children }: AnalysisRuntimeProviderProps) {
  const runtime = useExternalStoreRuntime({
    messages,
    convertMessage: translateMessage,
    isRunning,
    onNew: async (message) => {
      onSubmit(extractComposerText(message))
    },
    onCancel: async () => {
      onCancel()
    },
  })
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
}

export interface ThreadMessagesProps {
  /** 视口尾部附加内容（会话级导出横幅、quick 通道 Thread） */
  footer?: ReactNode
  /** 消息 hover「重新生成」回调（App 按消息定位前驱 user 查询重提交） */
  onRegenerate?: (messageId: string) => void
  /** 报告摘要卡「打开报告」回调（App 打开右侧面板；移动端由 App 端回退） */
  onOpenReport?: (msg: UIMessage) => void
  /** 点赞/点踩上报回调（add-user-feedback；App 按 session POST /api/feedback） */
  onFeedback?: (value: 'like' | 'dislike') => void
}

// 消息区：Viewport autoScroll 提供流式跟随/上翻暂停/回底恢复（delta spec）
export function ThreadMessages({ footer, onRegenerate, onOpenReport, onFeedback }: ThreadMessagesProps) {
  regenerateHandler = onRegenerate ?? null
  openReportHandler = onOpenReport ?? null
  feedbackHandler = onFeedback ?? null
  return (
    <ThreadPrimitive.Root className="h-full">
      <ThreadPrimitive.Viewport autoScroll className="h-full overflow-y-auto">
        <div className="w-full max-w-3xl mx-auto px-4 pt-20 pb-40 flex flex-col gap-6">
          <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage }} />
          {footer}
        </div>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  )
}
