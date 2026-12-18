import { test, expect } from '@playwright/test'

/**
 * 流状态层重构 · 场景验收（真实服务，docker localhost:5173，真实 LLM）
 * 6.2 流式进行中刷新页面 → 恢复后从断点续传，无重复、无缺失、思考不分裂
 *
 * 前置：docker compose up -d --build（后端 LLM 指向 opencode，前端为最新代码）
 */
const LLM_KEY = process.env.LLM_API_KEY || 'stub-key-for-e2e-test'

test.describe('场景验收 · 刷新恢复 @live', () => {
  test('快速模式流式进行中刷新，恢复后思考不分裂、续写同一回复', async ({ page }) => {
    test.setTimeout(150_000)

    await page.goto('/')
    await page.evaluate((key) => {
      // #48 起前端从 fa_llm_profiles 读取激活配置（无配置时强制拦截发送）。
      // 显式写入 profiles 模拟「已配置 LLM」用户；fa_api_key 仅作旧版兼容迁移来源。
      localStorage.setItem(
        'fa_llm_profiles',
        JSON.stringify({
          profiles: [
            {
              id: 'e2e-profile',
              name: 'E2E',
              config: { model: 'deepseek/deepseek-chat', baseUrl: '', apiKey: key, thinking: 'enabled' },
            },
          ],
          activeId: 'e2e-profile',
        }),
      )
      localStorage.setItem('fa_api_key', key)
      localStorage.setItem('fa_user_id', `e2e-refresh-${Date.now()}`)
      localStorage.removeItem('fa_current_session_id')
    }, LLM_KEY)
    await page.reload()
    await page.waitForTimeout(400)

    // 快速模式发起对话
    await page.getByRole('button', { name: /模式/ }).click()
    await page.getByRole('button', { name: /快速模式/ }).click()
    await page.getByPlaceholder(/输入问题/).fill('平安银行怎么样')
    await page.getByTestId('send-button').click()

    // 等待流式输出开始（思考横幅出现）
    await expect(page.getByText('思考中').first()).toBeVisible({ timeout: 30_000 })

    // 流式进行中刷新页面
    await page.reload()
    await page.waitForTimeout(600)

    // 关键断言 1：刷新后自动恢复会话，思考继续渲染（不停滞、不消失）
    await expect(
      page.getByText('思考中').first().or(page.getByText('思考已完成').first()),
    ).toBeVisible({ timeout: 30_000 })

    // 关键断言 2：思考不分裂——刷新后「思考中」（进行中）至多一个，
    // 且思考横幅总数不异常膨胀（同一条回复可有多个「思考已完成」分段）。
    await page.waitForTimeout(3000)
    const thinkingBanners = page.getByText(/思考中|思考已完成/)
    const count = await thinkingBanners.count()
    expect(count).toBeGreaterThan(0)
    expect(count).toBeLessThanOrEqual(5)
    expect(await page.getByText('思考中').count()).toBeLessThanOrEqual(1)

    // 关键断言 3：流式仍在进行（停止入口可见），且思考内容仍在视口内
    await expect(page.getByTestId('composer-stop')).toBeVisible({ timeout: 5_000 })
    await expect(thinkingBanners.first()).toBeVisible({ timeout: 15_000 })
  })

  test('深度模式流式进行中刷新：内容不消失，replay 重建完整管线与思考', async ({ page }) => {
    test.setTimeout(240_000)

    await page.goto('/')
    await page.evaluate((key) => {
      // 同上：显式写入 fa_llm_profiles 模拟已配置 LLM 用户（#48 起无配置会拦截发送）
      localStorage.setItem(
        'fa_llm_profiles',
        JSON.stringify({
          profiles: [
            {
              id: 'e2e-profile',
              name: 'E2E',
              config: { model: 'deepseek/deepseek-chat', baseUrl: '', apiKey: key, thinking: 'enabled' },
            },
          ],
          activeId: 'e2e-profile',
        }),
      )
      localStorage.setItem('fa_api_key', key)
      localStorage.setItem('fa_user_id', `e2e-deep-refresh-${Date.now()}`)
      localStorage.removeItem('fa_current_session_id')
    }, LLM_KEY)
    await page.reload()
    await page.waitForTimeout(400)

    // 用「新建分析」进入空态（确保模式切换入口可用，不受历史会话影响）
    await page.getByRole('button', { name: /新建分析/ }).first().click()
    await page.waitForTimeout(400)
    await page.getByRole('button', { name: /模式/ }).click()
    // 选择模式下拉中的「深度研究」项（含「5 层 Agent 流水线」描述，区别于模式切换按钮）
    await page.getByRole('button', { name: /5 层 Agent 流水线/ }).click()
    await page.getByPlaceholder(/输入股票名称或代码/).fill('分析热门股票')
    await page.getByTestId('send-button').click()

    // 等待流式输出开始（管线或思考出现；深度分析管线初始化较慢，放宽超时）
    await expect(
      page.getByText(/思考中|已识别|开始分析|正在分析/).first().or(page.getByTestId('pipeline-timeline').first()),
    ).toBeVisible({ timeout: 60_000 })

    // 流式进行中刷新页面
    await page.reload()
    await page.waitForTimeout(800)

    // 关键断言 1：刷新后自动恢复会话并进入分析视图（内容不永久消失）
    await expect(
      page.getByTestId('pipeline-timeline').first().or(page.getByText(/思考中|思考已完成|正在搜索|正在分析|已识别/).first()),
    ).toBeVisible({ timeout: 90_000 })

    // 关键断言 2：replay 重建了 user 消息（输入内容仍在消息流中）
    await expect(page.getByText('分析热门股票').first()).toBeVisible({ timeout: 30_000 })

    // 关键断言 3：内容不消失——刷新后管线/思考持续存在（非只出现刷新后新输出）
    await page.waitForTimeout(5000)
    await expect(
      page.getByText(/思考中|思考已完成|正在搜索|正在分析|已识别|开始分析/).first(),
    ).toBeVisible({ timeout: 30_000 })
  })
})
