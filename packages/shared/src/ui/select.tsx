import * as React from "react"
import { Select as PrismSelect } from "@llm011/prism-ui/react/select"

import { cn } from "../lib/utils"

/**
 * Select 兼容层（Prism 0.0.1）。
 *
 * 底层 Root / Trigger / Value / Content / Item 全部来自 Prism 0.0.1 的 Select，
 * 它们共享 Prism 内部自带的同一份 Base UI（1.10）Context。**切勿**在这里混入
 * `@base-ui/react/select`（当前工作区为 1.6）的 Portal/Positioner/Popup/List/
 * ScrollArrow——两份 Base UI 的 `SelectRootContext` 不互通，会直接抛
 * `SelectRootContext is missing`。本文件的 Group / GroupLabel / Separator 也因此
 * 使用原生 ARIA 角色（`role="group"` + `aria-labelledby`、`role="separator"`）实现，
 * 不依赖任何特定 Base UI 版本的 Context。
 *
 * 保留的 Ethan 公开契约：
 * - 全部 10 个导出名称不变；`Select` 仍是 Root（支持 `value/defaultValue/items/
 *   onValueChange/disabled/name/form/required` 等透传）。
 * - `SelectTrigger` 保留 `size="sm" | "default"` 与 `data-size`、`data-slot`。
 * - `SelectValue` 保留 `placeholder` 以及函数 children `(value) => ReactNode`。
 * - `SelectContent` 保留 `className` 透传（Prism `Content` 本身不接受 `className`，
 *   通过独立 Portal container + MutationObserver 把 Ethan 类名、`data-slot` 同步到
 *   `.prism-select-popup`，与 Dialog 兼容层同一模式）。
 * - 默认保持 `alignItemWithTrigger=false`：Prism `Content` 内部已固定为 `false`，
 *   选中项不会把弹窗整体顶到视口顶部。
 *
 * 与旧实现的差异（已在 docs/prism-ui-migration.md 记录）：
 * - Prism 0.0.1 `Content` 内部固定 `Positioner` 为 `align="start"`、`sideOffset={6}`、
 *   `collisionPadding={8}`，不开放 `side/align/sideOffset/alignOffset` 覆盖。类型上继续
 *   接受这些 props 以免破坏编译，但只透传语义注释、由 Prism 默认定位生效（当前 Ethan
 *   业务调用点均未传这些 props）。
 * - Prism `Content` 自带 `<List>` 包裹 children，无法把 `ScrollUpArrow/ScrollDownArrow`
 *   挂在 List 之外（塞进 children 会变成 listbox 的 option 干扰索引）。因此 Content 不再
 *   默认渲染上下滚动箭头，改由 `.prism-select-list` 原生滚动；`SelectScrollUpButton` /
 *   `SelectScrollDownButton` 保留导出供外部兼容，当前业务无调用点。
 */
const Select = PrismSelect.Root

const SelectGroupLabelContext = React.createContext<{
  labelId: string | undefined
  setLabelId: (id: string | undefined) => void
} | null>(null)

function SelectGroup({ className, children, ...props }: React.ComponentProps<"div">) {
  const [labelId, setLabelId] = React.useState<string | undefined>(undefined)
  const ctx = React.useMemo(() => ({ labelId, setLabelId }), [labelId])
  return (
    <SelectGroupLabelContext.Provider value={ctx}>
      <div
        role="group"
        aria-labelledby={labelId}
        data-slot="select-group"
        className={cn("scroll-my-1 p-1", className)}
        {...props}
      >
        {children}
      </div>
    </SelectGroupLabelContext.Provider>
  )
}

function SelectValue({ className, ...props }: React.ComponentProps<typeof PrismSelect.Value>) {
  return (
    <PrismSelect.Value
      data-slot="select-value"
      className={cn("flex flex-1 text-left", className)}
      {...props}
    />
  )
}

function SelectTrigger({
  className,
  size = "default",
  children,
  ...props
}: React.ComponentProps<typeof PrismSelect.Trigger> & {
  size?: "sm" | "default"
}) {
  return (
    <PrismSelect.Trigger
      data-slot="select-trigger"
      data-size={size}
      {...props}
      className={cn(
        "eth-prism-select-trigger flex w-fit items-center justify-between gap-1.5 rounded-lg border border-input bg-transparent py-2 pr-2 pl-2.5 text-sm whitespace-nowrap transition-colors outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 data-placeholder:text-muted-foreground data-[size=default]:h-8 data-[size=sm]:h-7 data-[size=sm]:rounded-[min(var(--radius-md),10px)] *:data-[slot=select-value]:line-clamp-1 *:data-[slot=select-value]:flex *:data-[slot=select-value]:items-center *:data-[slot=select-value]:gap-1.5 dark:bg-input/30 dark:hover:bg-input/50 dark:aria-invalid:border-destructive/50 dark:aria-invalid:ring-destructive/40 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
        className
      )}
    >
      {children}
    </PrismSelect.Trigger>
  )
}

type SelectSide = "top" | "right" | "bottom" | "left" | "inline-start" | "inline-end"
type SelectAlign = "start" | "center" | "end"

function SelectContent({
  className,
  children,
  // 以下定位 props 仅为兼容 Ethan 旧签名保留；Prism 0.0.1 Content 固定使用
  // align="start" / sideOffset={6} / alignItemWithTrigger={false}。
  side: _side,
  sideOffset: _sideOffset,
  align: _align,
  alignOffset: _alignOffset,
  alignItemWithTrigger: _alignItemWithTrigger = false,
  ...props
}: React.ComponentProps<"div"> & {
  side?: SelectSide
  sideOffset?: number
  align?: SelectAlign
  alignOffset?: number
  alignItemWithTrigger?: boolean
}) {
  void _side
  void _sideOffset
  void _align
  void _alignOffset
  void _alignItemWithTrigger

  // 稳定的 Portal 容器：页面挂载后即创建好，业务点开下拉时 Popup 直接挂进这里，
  // 避免每次开关都换 Portal 目标。
  const [container, setContainer] = React.useState<HTMLDivElement | null>(null)

  const contentClassName = cn(
    "relative isolate z-50 max-h-(--available-height) w-full min-w-36 origin-(--transform-origin) overflow-x-hidden overflow-y-auto rounded-lg bg-popover text-popover-foreground shadow-md ring-1 ring-foreground/10 duration-100",
    className
  )

  const latest = React.useRef({ contentClassName, props })
  latest.current = { contentClassName, props }

  const apply = React.useCallback(() => {
    if (!container) return
    const popup = container.querySelector<HTMLElement>(".prism-select-popup")
    if (!popup) return

    const current = latest.current
    if (popup.dataset.ethanClass !== current.contentClassName) {
      const nextClasses = current.contentClassName.split(/\s+/).filter(Boolean)
      const oldClasses = (popup.dataset.ethanClass ?? "").split(/\s+/).filter(Boolean)
      if (oldClasses.length > 0) popup.classList.remove(...oldClasses)
      popup.classList.add("eth-prism-select-popup", ...nextClasses)
      popup.dataset.ethanClass = current.contentClassName
    }
    if (popup.dataset.slot !== "select-content") popup.dataset.slot = "select-content"
    if (popup.dataset.alignTrigger !== "false") popup.dataset.alignTrigger = "false"

    if (current.props.style && typeof current.props.style === "object") {
      Object.assign(popup.style, current.props.style)
    }
    const allowedAttrs = current.props as Record<string, unknown>
    for (const [key, value] of Object.entries(allowedAttrs)) {
      if (!key.startsWith("data-") && !key.startsWith("aria-")) continue
      if (key === "data-slot" || value === undefined || value === null || typeof value === "function") continue
      if (popup.getAttribute(key) !== String(value)) {
        popup.setAttribute(key, String(value))
      }
    }
  }, [container])

  React.useLayoutEffect(() => {
    const el = document.createElement("div")
    el.setAttribute("data-slot", "select-portal-container")
    document.body.appendChild(el)
    setContainer(el)
    return () => {
      el.remove()
    }
  }, [])

  React.useLayoutEffect(() => {
    if (!container) return
    apply()
    const observer = new MutationObserver(apply)
    observer.observe(container, { childList: true, subtree: true })
    return () => {
      observer.disconnect()
    }
  }, [container, apply])

  React.useLayoutEffect(() => {
    apply()
  })

  return (
    <PrismSelect.Content container={container ?? undefined}>
      {children}
    </PrismSelect.Content>
  )
}

type SelectLabelProps = React.ComponentProps<"div">

function SelectLabel({ className, id, ...props }: SelectLabelProps) {
  const group = React.useContext(SelectGroupLabelContext)
  const fallbackId = React.useId()
  const resolvedId = id ?? `${fallbackId}-label`

  React.useEffect(() => {
    if (!group) return
    group.setLabelId(resolvedId)
    return () => group.setLabelId(undefined)
  }, [group, resolvedId])

  return (
    <div
      id={resolvedId}
      data-slot="select-label"
      className={cn("px-1.5 py-1 text-xs text-muted-foreground", className)}
      {...props}
    />
  )
}

function SelectItem({
  className,
  children,
  ...props
}: React.ComponentProps<typeof PrismSelect.Item>) {
  return (
    <PrismSelect.Item
      data-slot="select-item"
      className={cn(
        "relative flex w-full cursor-default items-center justify-between gap-1.5 rounded-md py-1.5 pr-2.5 pl-2 text-sm outline-hidden select-none focus:bg-accent focus:text-accent-foreground data-[selected]:bg-accent/50 data-[selected]:font-medium not-data-[variant=destructive]:focus:**:text-accent-foreground data-disabled:pointer-events-none data-disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
        className
      )}
      {...props}
    >
      {children}
    </PrismSelect.Item>
  )
}

function SelectSeparator({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      data-slot="select-separator"
      className={cn("pointer-events-none -mx-1 my-1 h-px bg-border", className)}
      {...props}
    />
  )
}

function SelectScrollUpButton({ className, children, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      aria-hidden="true"
      data-slot="select-scroll-up-button"
      className={cn(
        "flex w-full cursor-default items-center justify-center bg-popover py-1 text-muted-foreground [&_svg:not([class*='size-'])]:size-4",
        className
      )}
      {...props}
    >
      {children ?? <span>▲</span>}
    </div>
  )
}

function SelectScrollDownButton({ className, children, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      aria-hidden="true"
      data-slot="select-scroll-down-button"
      className={cn(
        "flex w-full cursor-default items-center justify-center bg-popover py-1 text-muted-foreground [&_svg:not([class*='size-'])]:size-4",
        className
      )}
      {...props}
    >
      {children ?? <span>▼</span>}
    </div>
  )
}

export {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectScrollDownButton,
  SelectScrollUpButton,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
}
