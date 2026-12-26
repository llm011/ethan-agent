"use client"

import * as React from "react"
import { RadioGroup as PrismRadioGroup } from "@llm011/prism-ui/react/radio-group"

import { cn } from "../lib/utils"

/**
 * RadioGroup 共享兼容层：底层直接用 Prism 0.2.0 的 `RadioGroup`（Base UI
 * `RadioGroup.Root` + `Radio.Root`/`Radio.Indicator`，共享 Prism 内置的同一份
 * Base UI Context），提供：
 * - 键盘方向键在选项间移动并选中（Base UI composite 行为）、单选组只有当前选中项可 Tab；
 * - `role="radiogroup"` / `role="radio"` + `aria-checked`（由 Base UI 写入）；
 * - 点击整行 label（含文字）也能切换；
 * - 受控 `value` + `onValueChange(value)`，或非受控 `defaultValue`；
 * - `disabled`（组级或单选项）、`name`/`form` 隐藏 input 表单取值。
 *
 * 和 Prism 原生 `RadioGroup.Item` 的差异：Prism 把 Item 包在一层固定类名
 * `.prism-radio` 的 `<label>` 里，并且只接受字符串/节点的 `label`；Ethan 历史上有
 * 「按钮式分段选择」（卡片内嵌的 pill 切换），所以这里保留 `RadioGroup` / `RadioGroupItem`
 * 两个导出（类似 Checkbox/Switch 的扁平 API），`RadioGroupItem` 由你自己包 `<label>`
 * 或直接放文案，`cva` 样式由调用方通过 `className` 覆盖。
 *
 * 行为注意：`RadioGroup.Item` 的 `onValueChange` 只回调**值变了**的切换（Base UI
 * 在点击已选中项时不会再次触发），调用方不需要再判断 `way !== opt.value`。
 */
type PrismRadioGroupProps<Value = any> = React.ComponentProps<typeof PrismRadioGroup.Root<Value>>

type RadioGroupProps<Value = any> = Omit<
  PrismRadioGroupProps<Value>,
  "className" | "onValueChange"
> & {
  className?: PrismRadioGroupProps["className"]
  onValueChange?: (value: Value) => void
}

function RadioGroup<Value = any>({
  className,
  onValueChange,
  ...props
}: RadioGroupProps<Value>) {
  return (
    <PrismRadioGroup.Root<Value>
      data-slot="radio-group"
      {...props}
      onValueChange={
        onValueChange
          ? (next: Value) => onValueChange(next)
          : undefined
      }
      className={(state) =>
        cn(
          "eth-prism-radio-group",
          typeof className === "function" ? className(state) : className,
        )
      }
    />
  )
}

type PrismRadioItemProps = React.ComponentProps<typeof PrismRadioGroup.Item>

type RadioGroupItemProps = Omit<PrismRadioItemProps, "className"> & {
  className?: PrismRadioItemProps["className"]
}

const RadioGroupItem = React.forwardRef<HTMLSpanElement, RadioGroupItemProps>(
  function RadioGroupItem({ className, ...props }, ref) {
    return (
      <PrismRadioGroup.Item
        ref={ref}
        data-slot="radio-group-item"
        {...props}
        className={(state) =>
          cn(
            "eth-prism-radio",
            typeof className === "function" ? className(state) : className,
          )
        }
      />
    )
  },
)

export { RadioGroup, RadioGroupItem }
