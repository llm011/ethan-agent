import * as React from "react"

import { cn } from "../lib/utils"

/**
 * Switch 兼容层。
 *
 * Prism 0.0.1 的 `Switch`（`@llm011/prism-ui/react/switch`）实现本身就是
 * `<label class="prism-switch"><input type="checkbox" role="switch" class="prism-switch__input">
 * <span class="prism-switch__track">…</span><span class="prism-switch__label">…</span></label>`，
 * 但它的 TS 签名只接收 `checked / onCheckedChange / label / disabled`，内部 `useId()`
 * 自生成 id，不透传 `id / name / value / form / required / defaultChecked / className /
 * aria-*`。若直接把 Prism `Switch` 包进组件，`name`/`form`/`form.reset()` 和外部
 * `<label htmlFor>` 契约都会丢。
 *
 * 因此这里复用 Prism Switch 的 DOM 结构与官方样式类（`.prism-switch*` 已在
 * `@llm011/prism-ui/styles.css` 中，由 `prism-base.css` 引入），底层仍是原生
 * `<input type="checkbox" role="switch">`，从而完整保留 Ethan 的原生表单契约：
 * `name`/`value`/`form`/`required`/`defaultChecked`/`checked`/`disabled`/`form.reset()`、
 * `ref`（指向 input）以及 `<label htmlFor>` 点击切换。
 *
 * 与 Prism 0.0.1 `Switch` 的差异：
 * - `label` 改为可选：传了 `label` 时渲染与 Prism 相同的包裹 `<label>` 结构；
 *   不传时只渲染开关本体（配 `aria-label` 或外部 `<label htmlFor>` 使用），避免出现空 label。
 * - `label` 支持 `React.ReactNode`（Prism 只接受 `string`）。
 */
type NativeInputProps = Omit<
  React.ComponentProps<"input">,
  "type" | "role" | "onChange" | "checked"
>

export interface SwitchProps extends NativeInputProps {
  checked?: boolean
  defaultChecked?: boolean
  onCheckedChange?: (checked: boolean) => void
  /** 可选的开关文案；不传时需自行提供 aria-label 或外部 <label htmlFor>。 */
  label?: React.ReactNode
  /** 透传给内部 <input> 的 className（覆盖开关 input 本身的样式场景很少，一般用 wrapperClassName）。 */
  inputClassName?: string
  /** 外层 label 的 className（仅在传了 label 时生效）。 */
  wrapperClassName?: string
}

const Switch = React.forwardRef<HTMLInputElement, SwitchProps>(function Switch(
  {
    checked,
    defaultChecked = false,
    onCheckedChange,
    label,
    disabled,
    id,
    required,
    className,
    inputClassName,
    wrapperClassName,
    ...props
  },
  forwardedRef,
) {
  const isControlled = checked !== undefined
  const [uncontrolledChecked, setUncontrolledChecked] = React.useState(Boolean(defaultChecked))
  const defaultCheckedRef = React.useRef(Boolean(defaultChecked))
  defaultCheckedRef.current = Boolean(defaultChecked)
  const localInputRef = React.useRef<HTMLInputElement | null>(null)

  const setInputRef = React.useCallback(
    (node: HTMLInputElement | null) => {
      localInputRef.current = node
      if (typeof forwardedRef === "function") forwardedRef(node)
      else if (forwardedRef && "current" in forwardedRef) {
        ;(forwardedRef as React.MutableRefObject<HTMLInputElement | null>).current = node
      }
    },
    [forwardedRef],
  )

  // 非受控时补齐 form.reset() 后 aria-checked 同步（input.checked 由浏览器原生恢复）。
  React.useEffect(() => {
    if (isControlled) return
    const form = localInputRef.current?.form
    if (!form) return
    let cancelled = false
    const onReset = () => {
      queueMicrotask(() => {
        if (!cancelled) setUncontrolledChecked(defaultCheckedRef.current)
      })
    }
    form.addEventListener("reset", onReset)
    return () => {
      cancelled = true
      form.removeEventListener("reset", onReset)
    }
  }, [isControlled])

  const effectiveChecked = isControlled ? Boolean(checked) : uncontrolledChecked

  const input = (
    <input
      ref={setInputRef}
      id={id}
      type="checkbox"
      role="switch"
      checked={checked}
      {...(isControlled ? {} : { defaultChecked })}
      disabled={disabled}
      required={required}
      aria-checked={effectiveChecked}
      onChange={(event) => {
        if (!isControlled) setUncontrolledChecked(event.target.checked)
        onCheckedChange?.(event.target.checked)
      }}
      data-slot="switch"
      className={cn("prism-switch__input", inputClassName)}
      {...props}
    />
  )

  const control = (
    <>
      {input}
      <span className="prism-switch__track" aria-hidden="true">
        <span className="prism-switch__thumb" />
      </span>
    </>
  )

  if (label !== undefined && label !== null) {
    return (
      <label
        htmlFor={id}
        data-disabled={disabled || undefined}
        data-slot="switch-label"
        className={cn("prism-switch", className, wrapperClassName)}
      >
        {control}
        <span className="prism-switch__label">{label}</span>
      </label>
    )
  }

  // 不传 label 时用 <span> 而非 <label> 包裹，避免调用方在外层再包 <label> 时产生非法嵌套 label；
  // input 自身铺满轨道区域仍可点击，外部 <label htmlFor={id}> 关联 id 也正常切换。
  return (
    <span
      data-disabled={disabled || undefined}
      data-slot="switch-wrapper"
      className={cn("prism-switch", className, wrapperClassName)}
    >
      {control}
    </span>
  )
})

export { Switch }
