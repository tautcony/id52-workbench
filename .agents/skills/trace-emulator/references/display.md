# 图标缺失、背光与显示条件

## 找到代码与断点

```sh
rg -n 'frame_raw|bind_display_io|def write|RAMWR' emu/runtime/session.py emu/hardware/board/*lcd*.py emu/core/memory.py
```

先在 frame_raw 看异常区域是否已有目标像素。若缺失，按控制器当前写窗口与目标矩形是否相交过滤写事件，记录窗口设置命令和首笔数据的客体 PC。若 PC 落在通用搬运循环，回到设置源地址和行宽的调用者，比较正常与异常两次资源指针、坐标和调用次数。完全无写时从正常样本的调用点往前找被跳过的条件分支。

## 如何解释观测结果

先核对图标语义和出现条件。对同一画面分别保存客体设置、绘制分支、控制器窗口及像素、服务端帧、浏览器显示。比较目标区域，避免时钟刷新影响全帧哈希。控制器正确时转 [流传输](stream.md)，尚未收到绘制命令时回查业务分支。

[1.27 小钟案例](../../../../docs/hardware/lcd-controller.md) 中用相同卡状态对比 Auto Power OFF 的 OFF 和 30min。观察 0x3D640 与图标变化。先在隔离快照改变该字节，再走 MENU → SET → Time Set → Auto Power OFF 返回主屏。若均能控制图标，结论限于绘制条件，不能推断倒计时或持久化。

背光另看控制引脚和亮度。以最后一次输入为起点，比较超时前后及再次输入后的状态。若 GRAM 保持而背光变化，查定时与端口。参考 test_build_127_auto_backlight_timeout_and_wake。
