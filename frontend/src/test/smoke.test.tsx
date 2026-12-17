import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { StatusBadge } from '../components/StatusBadge'

describe('vitest smoke test', () => {
  it('可渲染真实组件（StatusBadge）', () => {
    render(<StatusBadge status="active" />)
    expect(screen.getByTestId('status-badge')).toHaveAttribute('data-status', 'active')
  })
})
