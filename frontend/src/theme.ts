import { theme } from 'ant-design-vue';
import type { ThemeConfig } from 'ant-design-vue/es/config-provider/context';

export const workbenchTheme: ThemeConfig = {
  algorithm: theme.darkAlgorithm,
  token: {
    colorPrimary: '#0284c7',
    colorInfo: '#38bdf8',
    colorSuccess: '#34d399',
    colorWarning: '#fbbf24',
    colorError: '#f87171',
    colorBgBase: '#0b101b',
    colorBgLayout: '#0b101b',
    colorBgContainer: '#111827',
    colorBgElevated: '#162033',
    colorBgSpotlight: '#0f1a2b',
    colorBorder: '#273349',
    colorBorderSecondary: '#1c2740',
    colorText: '#e2e8f0',
    colorTextSecondary: '#94a3b8',
    colorTextTertiary: '#64748b',
    colorTextQuaternary: '#475569',
    borderRadius: 6,
    borderRadiusLG: 10,
    borderRadiusSM: 4,
    fontSize: 12,
    controlHeight: 30,
    controlHeightSM: 24,
    controlHeightLG: 36,
    fontFamily:
      "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', 'Inter', sans-serif",
    boxShadow: '0 10px 30px rgba(0, 0, 0, 0.5)',
    boxShadowSecondary: '0 8px 24px rgba(0, 0, 0, 0.45)',
  },
  components: {
    Modal: {
      colorBgElevated: '#111827',
      colorTextHeading: '#f1f5f9',
    },
    Segmented: {
      colorBgLayout: '#0b101b',
      colorBgElevated: '#1e293b',
      colorTextLabel: '#94a3b8',
      colorText: '#f8fafc',
    },
    Select: {
      colorBgContainer: '#0f172a',
      controlItemBgActive: 'rgba(2, 132, 199, 0.22)',
      controlItemBgHover: 'rgba(51, 65, 85, 0.45)',
    },
    Input: {
      colorBgContainer: '#0f172a',
    },
    InputNumber: {
      colorBgContainer: '#0f172a',
    },
    Slider: {
      colorPrimaryBorder: '#38bdf8',
      colorPrimaryBorderHover: '#7dd3fc',
      colorFillTertiary: '#1e293b',
      colorFillSecondary: '#334155',
    },
    Tooltip: {
      colorBgSpotlight: '#0f172a',
    },
  },
};
