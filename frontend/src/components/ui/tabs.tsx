"use client";
import * as T from "@radix-ui/react-tabs";
import { cn } from "@/lib/utils";

export const Tabs = T.Root;
export function TabsList({ className, ...p }: T.TabsListProps) {
  return <T.List className={cn("inline-flex gap-1 rounded-lg border border-edge bg-panel-2 p-1", className)} {...p} />;
}
export function TabsTrigger({ className, ...p }: T.TabsTriggerProps) {
  return <T.Trigger className={cn("rounded-md px-3 py-1 text-xs text-muted data-[state=active]:bg-panel data-[state=active]:text-accent", className)} {...p} />;
}
export const TabsContent = T.Content;
