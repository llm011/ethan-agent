import * as React from "react"
import { Checkbox as PrismCheckbox } from "@llm011/prism-ui/react/checkbox"
import { CheckIcon } from "lucide-react"

import { cn } from "../lib/utils"

/**
 * Checkbox 兼容层：底层为 Prism 0.0.1 的 Checkbox（Base UI `Checkbox.Root` +
 * `Checkbox.Indicator`）。Base UI 的 Root 渲染为 `span[role="checkbox"]`，同时
 * 在旁渲染一个隐藏的原生 `<input type="checkbox">`（受控 input），因此提交取值、
 * `name`、`value`、`checked`/`defaultChecked`、`disabled`、`required`、`form` 均可用。
 *
 * 补齐的原生契约：Base UI 的非受控 Checkbox 默认**不响应** `form.reset()`（隐藏
 * input 是 React 受控的，reset 只改 DOM defaultChecked，组件 state 不会恢复）。
 * 这里把勾选状态收敛到组件内部（受控时跟随 `checked` prop），并监听所属 form 的
 * `reset` 事件，在原生 reset 完成后把勾选态恢复为 `defaultChecked`。
 *
 * 与原生 `<input type="checkbox">` 的差异（调用方迁移时注意）：
 * - 没有 `onChange`；状态回调使用 `onCheckedChange(checked)`。
 * - `ref` 指向 Base UI 的 Root（`span`），不是 input；隐藏 input 的 ref 用 `inputRef`。
 * - `<label htmlFor="id">` 关联的是隐藏 input 的 id，Root 通过 `aria-labelledby` 关联
 *   label；通过 `id` + `<label htmlFor>` 点击仍能切换状态。
 * - 自带 Prism 的方块视觉（`prism-checkbox-root` / `prism-checkbox-indicator`）。
 * - **半选态（indeterminate）原生 input 不支持**：Base UI 的 Root 接受 `indeterminate`
 *   prop（会在 Root 上写 `data-indeterminate`、隐藏 input 上写 `indeterminate`）。本兼容层
 *   把 `indeterminate` 补齐为组件级 prop：
 *   - 视觉与 `aria` 跟随该 prop；
 *   - **点击后 `onCheckedChange(next)` 回传的不是「取反」而是「从此刻起应当切换到的值」**，
 *     语义由调用方决定（如全选组：半选点击 → 全选，即 `next = true`），与原生
 *     `<input>` 半选点击后变全选一致。
 * - `onCheckedChange` 的 `next` 在受控模式下可能与你传入的 `checked` 不相等（例如半选代
 *     表部分选中，点击后应为全选）：调用方必须把 `next` 写回 `checked` 才算闭环。
 */
type PrismCheckboxProps = React.ComponentProps<typeof PrismCheckbox.Root>

type CheckboxProps = Omit<PrismCheckboxProps, "className" | "onCheckedChange"> & {
  className?: PrismCheckboxProps["className"]
  /** 半选态（如「全选当前筛选」）：视觉与 aria-checked=mixed，点击后回传的下一个值由调用方按组语义决定。 */
  indeterminate?: boolean
  onCheckedChange?: (checked: boolean) => void
}

function assignRef<T>(ref: React.Ref<T> | undefined, node: T | null) {
  if (typeof ref === "function") ref(node)
  else if (ref && "current" in ref) {
    ;(ref as React.MutableRefObject<T | null>).current = node
  }
}

const Checkbox = React.forwardRef<HTMLSpanElement, CheckboxProps>(function Checkbox(
  {
    className,
    checked: controlledChecked,
    defaultChecked = false,
    indeterminate: indeterminateProp = false,
    onCheckedChange,
    inputRef,
    form: formAttr,
    children,
    ...props
  },
  forwardedRef,
) {
  const rootRef = React.useRef<HTMLSpanElement | null>(null)
  const setRootRef = React.useCallback(
    (node: HTMLSpanElement | null) => {
      rootRef.current = node
      assignRef(forwardedRef, node)
    },
    [forwardedRef],
  )

  const isControlled = controlledChecked !== undefined
  const [uncontrolledChecked, setUncontrolledChecked] = React.useState(Boolean(defaultChecked))
  const defaultCheckedRef = React.useRef(Boolean(defaultChecked))
  defaultCheckedRef.current = Boolean(defaultChecked)

  React.useEffect(() => {
    let form: HTMLFormElement | null = null
    if (formAttr && typeof document !== "undefined") {
      const byId = document.getElementById(formAttr)
      if (byId instanceof HTMLFormElement) form = byId
    }
    if (!form && rootRef.current) {
      // Root span 后面紧跟 Base UI 渲染的隐藏 input，其 .form 已包含 form 属性关联。
      let sibling = rootRef.current.nextElementSibling
      while (sibling) {
        if (sibling instanceof HTMLInputElement && sibling.type === "checkbox") {
          form = sibling.form
          break
        }
        if (sibling instanceof HTMLElement && sibling.getAttribute("role") === "checkbox") break
        sibling = sibling.nextElementSibling
      }
    }

    const targetForm = form
    if (!targetForm) return

    let cancelled = false
    const onReset = () => {
      queueMicrotask(() => {
        if (!cancelled) setUncontrolledChecked(defaultCheckedRef.current)
      })
    }
    targetForm.addEventListener("reset", onReset)
    return () => {
      cancelled = true
      targetForm.removeEventListener("reset", onReset)
    }
  }, [formAttr])

  return (
    <PrismCheckbox.Root
      ref={setRootRef}
      data-slot="checkbox"
      {...props}
      form={formAttr}
      // 非受控态已由上方 state 管理并以受控方式传给 Prism（以便响应 form.reset），
      // 因此这里只传 checked、不传 defaultChecked，避免向 Root 同时给两个属性造成语义歧义。
      checked={isControlled ? controlledChecked : uncontrolledChecked}
      indeterminate={indeterminateProp}
      inputRef={inputRef}
      onCheckedChange={(next) => {
        const value = Boolean(next)
        if (!isControlled) setUncontrolledChecked(value)
        onCheckedChange?.(value)
      }}
      className={(state) =>
        cn(
          "eth-prism-checkbox",
          typeof className === "function" ? className(state) : className,
        )
      }
    >
      {children ?? (
        <CheckboxIndicator>
          <CheckIcon className="size-3.5" strokeWidth={3} />
        </CheckboxIndicator>
      )}
    </PrismCheckbox.Root>
  )
})

type CheckboxIndicatorProps = React.ComponentProps<typeof PrismCheckbox.Indicator>

function CheckboxIndicator({ className, ...props }: CheckboxIndicatorProps) {
  return (
    <PrismCheckbox.Indicator
      data-slot="checkbox-indicator"
      {...props}
      className={(state) =>
        cn(
          "eth-prism-checkbox-indicator",
          typeof className === "function" ? className(state) : className,
        )
      }
    />
  )
}

export { Checkbox, CheckboxIndicator }
