import * as React from "react"
import { Table as PrismTable } from "@llm011/prism-ui/react/table"

import { cn } from "../lib/utils"

function Table({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable>) {
  return (
    <PrismTable
      data-slot="table"
      className={cn("eth-table", className)}
      edge={false}
      hover={false}
      dividers="none"
      {...props}
    />
  )
}

function TableHeader({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable.Header>) {
  return (
    <PrismTable.Header
      data-slot="table-header"
      className={cn(className)}
      {...props}
    />
  )
}

function TableBody({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable.Body>) {
  return (
    <PrismTable.Body
      data-slot="table-body"
      className={cn(className)}
      {...props}
    />
  )
}

function TableRow({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable.Row>) {
  return (
    <PrismTable.Row
      data-slot="table-row"
      className={cn(className)}
      {...props}
    />
  )
}

function TableHead({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable.Head>) {
  return (
    <PrismTable.Head
      data-slot="table-head"
      className={cn(className)}
      {...props}
    />
  )
}

function TableCell({
  className,
  ...props
}: React.ComponentProps<typeof PrismTable.Cell>) {
  return (
    <PrismTable.Cell
      data-slot="table-cell"
      className={cn(className)}
      {...props}
    />
  )
}

export {
  Table,
  TableHeader,
  TableBody,
  TableRow,
  TableHead,
  TableCell,
}
