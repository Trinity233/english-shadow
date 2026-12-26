import { describe, expect, it } from 'vitest';
import { clampMenuPosition, rectsOverlap } from '../contextMenuPosition';

describe('右键菜单位置与遮挡纯函数', () => {
  it('视口中部位置保持原样', () => {
    expect(clampMenuPosition(40, 50, 180, 120, 1280, 760)).toEqual({ left: 40, top: 50 });
  });

  it('靠近右/下边缘时完整收回视口内并留 8px 边距', () => {
    expect(clampMenuPosition(1250, 740, 180, 120, 1280, 760)).toEqual({
      left: 1280 - 180 - 8,
      top: 760 - 120 - 8,
    });
  });

  it('负坐标被夹回最小边距，菜单尺寸大于视口时也不产生负坐标', () => {
    expect(clampMenuPosition(-50, -20, 180, 120, 1280, 760)).toEqual({ left: 8, top: 8 });
    expect(clampMenuPosition(10, 10, 2000, 2000, 300, 200)).toEqual({ left: 8, top: 8 });
  });

  it('rectsOverlap 严格判断正面积交集，边缘相接不算重叠', () => {
    const a = { left: 200, top: 100, right: 380, bottom: 220 };
    expect(rectsOverlap(a, { left: 300, top: 120, right: 600, bottom: 300 })).toBe(true);
    expect(rectsOverlap(a, { left: 380, top: 120, right: 600, bottom: 300 })).toBe(false);
    expect(rectsOverlap(a, { left: 10, top: 120, right: 200, bottom: 300 })).toBe(false);
    expect(rectsOverlap(a, { left: 10, top: 20, right: 190, bottom: 90 })).toBe(false);
  });
});
