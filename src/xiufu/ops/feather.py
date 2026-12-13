"""分区羽化：替换区的羽化宽度随高度变（第22镜：墙和人身上 12px，地板上 56px）。

地板木纹在补丁里是重新生成的，替换区里外都和原片差 4–7 色阶，没有能藏接缝的地方，只能加宽过渡；
人身上、墙上过渡太宽会把补丁的东西带出替换区。所以按行插值：「羽化」= [[原片 y, 宽度], ...]。
做法（照搬 第22镜 保头合成.py alpha_floor）：替换区外按到替换区的距离做余弦过渡，过渡宽度按所在行插值。
调色参照（外圈）按原来的矩形羽化算，不随这里变。
"""
import numpy as np, cv2

from . import Op, register


@register
class 分区羽化(Op):
    种类 = '分区羽化'
    阶段 = '替换区'
    说明 = '替换区的羽化宽度按高度变：[[原片 y, 宽度像素], ...] 之间线性插值（两头外按端值）。用在接缝必须压在没法藏的地方（如重新生成的地板）'
    参数说明 = {'补丁': (None, '改哪个补丁（名字）；不给 = 所有补丁'),
              '羽化': ([[1440, 12], [1500, 56]], '[[原片 y, 羽化宽度], ...]，按 y 从小到大')}

    def 准备(self):
        T = self.T
        X0, Y0, W, H = T.ws
        pts = sorted(self.p['羽化'])
        for P in T.patches:
            if self.p['补丁'] is not None and P.name != self.p['补丁']: continue
            inside = np.zeros((H, W), np.uint8)
            if P.inside is not None: inside[P.inside] = 1          # 用笔刷改过替换区：按改过的形状
            else:
                for x0, y0, x1, y1 in P.cfg['替换区']: inside[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = 1
            d = cv2.distanceTransform(1 - inside, cv2.DIST_L2, 5)
            ys = np.arange(H, dtype=np.float32) + Y0
            f = np.interp(ys, [y for y, _ in pts], [w for _, w in pts]).astype(np.float32)[:, None]
            t = np.clip(1 - d / f, 0, 1)
            P.alpha = (0.5 - 0.5 * np.cos(np.pi * t)).astype(np.float32)[..., None]
