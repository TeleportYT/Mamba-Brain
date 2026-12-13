"use client";
import * as React from "react";
import * as D from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export const Dialog = D.Root;
export const DialogTrigger = D.Trigger;

export function DialogContent({ className, children, title, side, icon }: {
  className?: string; children: React.ReactNode; title: string; side?: boolean; icon?: React.ReactNode;
}) {
  return (
    <D.Portal>
      <D.Overlay className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm" />
      <D.Content
        className={cn(
          "fixed z-50 border border-edge bg-panel shadow-2xl outline-none",
          side ? "right-0 top-0 h-full w-full max-w-[860px] border-y-0 border-e-0" : "left-1/2 top-1/2 max-h-[85vh] w-full max-w-2xl -translate-x-1/2 -translate-y-1/2 rounded-xl",
          className,
        )}
      >
        <div className="flex items-center justify-between gap-3 border-b border-edge px-6 py-4">
          <D.Title className="flex items-center gap-2 text-[19px] font-semibold">{icon}{title}</D.Title>
          <D.Close className="text-muted hover:text-text"><X size={20} /></D.Close>
        </div>
        <D.Description className="sr-only">{title}</D.Description>
        <div className="max-h-[calc(85vh-4rem)] overflow-y-auto p-6 data-[side=true]:max-h-[calc(100vh-4rem)]" data-side={side}>
          {children}
        </div>
      </D.Content>
    </D.Portal>
  );
}
