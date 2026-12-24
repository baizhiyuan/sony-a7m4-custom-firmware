# 自定义创意外观页没有用到的事件

[中文说明](../../../methods/08-custom-lut/IMPLEMENTATION.md#page-events)

`process_event`（`0x01F0581C`）把事件交给打开的页面。页面返回 0，这个事件就丢掉了：外观页在最底层，下面没有别的页面。自定义创意外观的两个页面（列表 `0xD9`、编辑 `0xDA`）只处理列表自己的按键，再把半按、电源、眼部传感器和屏幕翻转转给原厂，其余都返回 0。

- `look_page_events.S`：两个接入点，都在调用页面之后。自定义页面会检查调用的返回地址，所以不能改调用本身。
- `look_page_events.c`：页面返回 0 时，把反映相机状态的事件交给原厂同一页面的处理函数，并采用它的返回值。

| 接入点 | 原指令 | 经过的事件 |
|---|---|---|
| `0x01F05B4C`，继续于 `0x01F05B50` | `uxtb w3, w0` | 按键、传感器（类型 0）和遥控（类型 5） |
| `0x01F05D58`，继续于 `0x01F05D5C` | `uxtb w0, w0` | 机型通知（类型 3） |

| 符号 | 地址 |
|---|---|
| `stock_look_page_event` | `0x01AAC9D4` |
| `stock_look_edit_page_event` | `0x01AAD05C` |

[`build_usb_ssd_ap_uxc.py`](../../usb-ssd-recording/build_usb_ssd_ap_uxc.py) 会编译这两个文件并写入接入点。没有使用自定义页面源码里的地址，换了外观模块的布局也能用。如果页面源码以后自己转交这些事件，请去掉接入点，否则个别事件会处理两次。

English: `process_event` drops an event when the open page answers 0. The custom Creative Look pages answer 0 to everything that is not a key for their list, including the notices that give the shutter back and register the memory cards, released keys, the end of a zoom movement, the mode dial, connectors and the remote control. The two hooks run after the page has answered and give such an event to the event function of Sony's own page. Remove them if the page source ever passes these events on by itself.
