import React, { useCallback } from 'react';
import { useLayoutCircular } from '@react-sigma/layout-circular';
import { useLayoutForce } from '@react-sigma/layout-force';
import { useLayoutForceAtlas2 } from '@react-sigma/layout-forceatlas2';
import { useSigma } from '@react-sigma/core';
import { Button, Dropdown, Space } from 'antd';
import { DownOutlined } from '@ant-design/icons';
import { t } from '@/i18n';

interface LayoutControlProps {
  onLayoutApplied?: () => void;
}

const LayoutControl: React.FC<LayoutControlProps> = ({ onLayoutApplied }) => {
  const sigma = useSigma();
  const { assign: assignCircularLayout } = useLayoutCircular({
    scale: 100,
    center: 0,
    dimensions: ['x', 'y']
  });

  const { assign: assignForceAtlas2Layout } = useLayoutForceAtlas2({
    settings: {
      barnesHutOptimize: true,
      strongGravityMode: false,
      gravity: 1,
      scalingRatio: 10,
      edgeWeightInfluence: 1,
      linLogMode: false,
      adjustSizes: false,
      outboundAttractionDistribution: false,
      slowDown: 1,
    },
    iterations: 100,
  });

  const { assign: assignForceLayout } = useLayoutForce({
    settings: {
      gravity: 1,
      repulsion: 1000,
      attraction: 1,
    },
  });

  const handleApplyCircularLayout = useCallback(() => {
    try {
      if (sigma) {
        // Apply the circular layout to spread nodes in a circular/star pattern
        assignCircularLayout();
        console.log('Applied circular layout successfully');

        // Center the camera after applying layout
        sigma.getCamera().animatedReset({ duration: 500 });

        onLayoutApplied?.();
      }
    } catch (error) {
      console.error('Error applying circular layout:', error);
    }
  }, [sigma, assignCircularLayout, onLayoutApplied]);

  const handleApplyForceAtlas2Layout = useCallback(() => {
    try {
      if (sigma) {
        // Apply the Force Atlas 2 layout for a more natural distribution
        assignForceAtlas2Layout();
        console.log('Applied Force Atlas 2 layout successfully');

        // Center the camera after applying layout
        sigma.getCamera().animatedReset({ duration: 500 });

        onLayoutApplied?.();
      }
    } catch (error) {
      console.error('Error applying Force Atlas 2 layout:', error);
    }
  }, [sigma, assignForceAtlas2Layout, onLayoutApplied]);

  const handleApplyForceLayout = useCallback(() => {
    try {
      if (sigma) {
        // Apply the Force layout for a more natural distribution
        assignForceLayout();
        console.log('Applied Force layout successfully');

        // Center the camera after applying layout
        sigma.getCamera().animatedReset({ duration: 500 });

        onLayoutApplied?.();
      }
    } catch (error) {
      console.error('Error applying Force layout:', error);
    }
  }, [sigma, assignForceLayout, onLayoutApplied]);

  const handleApplyRandomLayout = useCallback(() => {
    try {
      if (sigma) {
        const graph = sigma.getGraph();

        // Generate random positions for all nodes
        graph.forEachNode((node) => {
          graph.setNodeAttribute(node, 'x', Math.random());
          graph.setNodeAttribute(node, 'y', Math.random());
        });

        console.log('Applied random layout successfully');

        // Center the camera after applying layout
        sigma.getCamera().animatedReset({ duration: 500 });

        onLayoutApplied?.();
      }
    } catch (error) {
      console.error('Error applying random layout:', error);
    }
  }, [sigma, onLayoutApplied]);

  const layoutMenu = {
    items: [
      {
        key: 'circular',
        label: t('circularLayout'),
        onClick: handleApplyCircularLayout,
      },
      {
        key: 'force-atlas',
        label: t('forceAtlas2Layout'),
        onClick: handleApplyForceAtlas2Layout,
      },
      {
        key: 'force',
        label: t('forceLayout'),
        onClick: handleApplyForceLayout,
      },
      {
        key: 'random',
        label: t('randomLayout'),
        onClick: handleApplyRandomLayout,
      },
    ],
  };

  return (
    <Dropdown menu={layoutMenu} trigger={['click']} placement="bottomRight">
      <Button
        className="kg-px-3 kg-py-2 kg-bg-white kg-border kg-border-gray-300 kg-rounded kg-shadow kg-hover:kg-bg-gray-50 kg-text-sm kg-font-medium kg-mr-2"
        title={t('applyLayoutTooltip')}
      >
        <Space>
          {t('layout')}
          <DownOutlined />
        </Space>
      </Button>
    </Dropdown>
  );
};

export default LayoutControl;