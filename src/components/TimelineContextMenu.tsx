import { useEffect, useRef } from 'react';
import { api } from '../api';
import { Check, type LucideIcon } from 'lucide-react';

export interface TlMenuItem {
  id?: string;
  label: string;
  shortcut?: string;
  icon?: LucideIcon;
  disabled?: boolean;
  danger?: boolean;
  checked?: boolean;
  onSelect?: () => void;
  type?: 'item' | 'separator';
}

export interface ContextMenuState {
  kind: 'background' | 'originalVoice' | 'recording' | 'blank' | 'clip';
  x: number;
  y: number;
  clickTime: number;
  targetId: string;
}

export function TimelineContextMenu({
  menu,
  items,
  onClose,
}: {
  menu: ContextMenuState | null;
  items: TlMenuItem[];
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!menu) return;
    const onPointerDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && ref.current?.contains(t)) return;
      void api.logEvent('INFO', 'contextmenu close reason=outside-pointerdown');
      onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        void api.logEvent('INFO', 'contextmenu close reason=escape');
        onClose();
      }
    };
    const onBlur = () => {
      void api.logEvent('INFO', 'contextmenu close reason=window-blur');
      onClose();
    };
    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('blur', onBlur);
    };
  }, [menu, onClose]);

  if (!menu) return null;

  const itemCount = items.filter((i) => i.type !== 'separator').length;
  const sepCount = items.length - itemCount;
  const estH = itemCount * 31 + sepCount * 9 + 12;
  const estW = 276;
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1440;
  const vh = typeof window !== 'undefined' ? window.innerHeight : 900;
  const left = Math.max(6, Math.min(menu.x, vw - estW - 8));
  const top = Math.max(6, Math.min(menu.y, vh - estH - 8));

  return (
    <div
      ref={ref}
      className="es-context-menu es-tl-context-menu"
      id="es-tl-context-menu"
      role="menu"
      aria-label="时间轴上下文菜单"
      data-menu-kind={menu.kind}
      style={{ left: `${left}px`, top: `${top}px` }}
      onContextMenu={(e) => e.preventDefault()}
      onPointerDown={(e) => e.stopPropagation()}
    >
      {items.map((item, idx) => {
        if (item.type === 'separator') {
          return <div key={`sep-${idx}`} className="es-menu-sep" role="separator" />;
        }
        const Icon = item.icon;
        return (
          <button
            key={item.id ?? `${item.label}-${idx}`}
            id={item.id}
            type="button"
            role="menuitem"
            className={`es-tl-menu-item${item.danger ? ' is-danger' : ''}`}
            disabled={item.disabled}
            onClick={(e) => {
              e.stopPropagation();
              if (item.disabled) return;
              onClose();
              item.onSelect?.();
            }}
          >
            <span className="es-tl-menu-icon">
              {item.checked ? <Check size={13} /> : Icon ? <Icon size={13} /> : null}
            </span>
            <span className="es-tl-menu-label">{item.label}</span>
            {item.shortcut && <span className="es-tl-menu-shortcut">{item.shortcut}</span>}
          </button>
        );
      })}
    </div>
  );
}
