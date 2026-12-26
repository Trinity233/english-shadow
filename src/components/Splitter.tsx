import { useRef } from 'react';
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from 'lucide-react';

interface SplitterProps {
  /** vertical：竖直分隔条（左右拖动）；horizontal：水平分隔条（上下拖动） */
  orientation: 'vertical' | 'horizontal';
  label: string;
  /** 收起/展开按钮的 DOM id（同时用于派生拖拽手柄 id：<id>-handle） */
  id?: string;
  onDelta: (delta: number) => void;
  onEnd?: () => void;
  collapsed?: boolean;
  onToggle?: () => void;
}

/**
 * 可拖拽分隔条 + 收起/展开按钮。
 * 按钮必须放在 role="separator" 之外：separator 的子元素会被无障碍树裁剪，
 * 导致键盘与读屏用户无法访问该按钮。
 */
export function Splitter({
  orientation,
  label,
  id,
  onDelta,
  onEnd,
  collapsed,
  onToggle,
}: SplitterProps) {
  const last = useRef<number | null>(null);

  const handleDown = (event: React.PointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    last.current = orientation === 'vertical' ? event.clientX : event.clientY;
  };

  const handleMove = (event: React.PointerEvent<HTMLDivElement>) => {
    if (last.current === null) return;
    const now = orientation === 'vertical' ? event.clientX : event.clientY;
    const delta = now - last.current;
    last.current = now;
    if (delta !== 0) onDelta(delta);
  };

  const handleUp = () => {
    if (last.current === null) return;
    last.current = null;
    onEnd?.();
  };

  const toggleIcon =
    orientation === 'vertical'
      ? collapsed
        ? <ChevronRight size={12} />
        : <ChevronLeft size={12} />
      : collapsed
        ? <ChevronDown size={12} />
        : <ChevronUp size={12} />;

  return (
    <div
      className={`es-splitter-wrap es-splitter-${orientation}${collapsed ? ' is-collapsed' : ''}`}
    >
      <div
        id={id ? `${id}-handle` : undefined}
        className="es-splitter"
        role="separator"
        aria-label={label}
        aria-orientation={orientation}
        onPointerDown={handleDown}
        onPointerMove={handleMove}
        onPointerUp={handleUp}
        onPointerCancel={handleUp}
      />
      {onToggle && (
        <button
          type="button"
          id={id}
          className="es-splitter-toggle"
          title={collapsed ? '展开' : '收起'}
          aria-label={collapsed ? '展开面板' : '收起面板'}
          onClick={onToggle}
        >
          {toggleIcon}
        </button>
      )}
    </div>
  );
}
