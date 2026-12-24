"""Advanced interactive workflows; every invocation acquires a fresh full backup."""
import json
import time

from .common import ToolError, read_json, require


ACTIONS = ("menu", "backup", "unlock", "set_version", "restore", "restore_official")


def run_maintenance(engine, *, action="menu", destination=None, enter=True,
                read=input, write=print):
    """Keep backup, preparation and writes in one Engine / process session.

    Input is always data, never a shell command. There is no image-path or
    skip-backup parameter, and a preselected action is shown only after backup.
    """
    require(action in ACTIONS, "ACTION", "Unknown maintenance action")
    previous = engine.callback
    last_progress = None

    def progress(item):
        nonlocal last_progress
        if item.get("total"):
            percent = min(100, int(item.get("completed", 0) / item["total"] * 100))
            marker = (item["phase"], item.get("partition"), percent)
            if marker == last_progress:
                return
            last_progress = marker
            write(f'{item["phase"]}: {item.get("partition", "")} {percent}%'
                  + (f' ({item["index"]}/{item["count"]})' if "index" in item else ""))
        if item.get("message"):
            write(item["message"])

    def show(result):
        write(json.dumps(result, ensure_ascii=False, indent=2))

    def read_path(prompt):
        return read(prompt).strip().strip('"') or None  # Windows Explorer copies a path with quotes

    def ask_restore():
        """From which backup, and which partition. After a failed write, Enter answers both."""
        failed = engine.failed_writes()
        last = max(failed, key=lambda name: failed[name]["started"], default="")
        offered = failed[last]["backup"] if last else None
        if last:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(failed[last]["started"]))
            write(f"{last} 在 {when} 写入失败。失败之前的完整备份 / Full backup made before the failed write:\n{offered}")
        if offered and not offered.is_dir():
            write("它已不在原来的位置 / It is no longer there")
            offered = None
        folder = read_path("完整备份目录（留空使用上面这份） / Full backup folder (blank = the one above): " if offered else
                           "完整备份目录（留空使用本次备份） / Full backup folder (blank = this session): " if action == "menu" else
                           "完整备份目录（写入失败之前的那份） / Full backup folder (made before the failed write): ") or offered
        allowed = [p["name"] for p in engine.status()["partitions"] if p["writable"]]
        write("可恢复分区 / Restorable partitions: " + ", ".join(allowed))
        name = read(f"分区名（留空为 {last}） / Partition (blank = {last}): " if last else "分区名 / Partition: ").strip() or last
        return {"source_backup": folder, "partition": name}, failed.get(name)

    def restore_is_needed(plan, failed):
        """A backup made after the failed write contains the damaged partition, so writing it back repairs nothing."""
        name = plan["partition"]
        after = failed and read_json(plan["evidence"]["restore_manifest"]).get("created", 0) > failed["started"]
        better = f'请改用失败之前的 / Use the one made before the failed write: {failed["backup"]}' if after else ""
        if not plan["no_change"]:
            if after:
                write(f"注意：这份备份是在写入失败之后做的，里面的 {name} 可能已经损坏。{better}")
            return True
        if failed and not after:
            write(f"{name} 和写入失败之前完全相同，不需要恢复。 / {name} is the same as before the failed write; nothing to restore.")
            return False
        own = plan["evidence"]["restore_session"] == plan["session"]
        raise ToolError("NO_CHANGE", f"{name} 和所选备份完全相同，没有写入 / Nothing written: {name} equals this backup", better or (
            "这是本次刚做的备份。请选择写入失败之前的那份 / This backup was made just now. Choose the one made before the failed write" if own else
            "如果这份备份是写入失败之前做的，就不需要恢复；否则请选择更早的一份 / Nothing to restore if it was made before the failed write; otherwise choose an earlier one"))

    def perform(selected):
        params, failed = {}, None
        if selected == "set_version":
            show(engine.inspect())
            value = read("新版本号（留空仅查看） / New version (blank = view only): ").strip()
            if not value:
                return
            params["value"] = value
        elif selected == "unlock":
            key = read_path("公钥 PEM 路径（留空生成自己的密钥） / Public PEM (blank = generate): ")
            if not key:
                pair = engine.keygen()
                show(pair)
                write("请离线保存私钥 / Store your private key offline.")
                key = pair["public_key"]
            params["public_key_path"] = key
        elif selected == "restore_official":
            params["source_backup"] = read_path("完整备份目录（留空使用本次备份） / Full backup folder (blank = this session): ")
        elif selected == "restore":
            params, failed = ask_restore()
        plan = engine.prepare(selected, **params)
        if selected == "restore" and not restore_is_needed(plan, failed):
            return
        show(plan)
        write("确认刷写后请保持供电，等待全分区读回校验。 / Keep power connected until readback finishes.")
        answer = read(f'输入完整确认文字；留空取消 / Type exactly; blank cancels:\n{plan["confirmation"]}\n> ')
        if answer != plan["confirmation"]:
            write("已取消，未写入 / Cancelled, no write.")
            return
        try:
            show(engine.apply(plan["plan_id"], answer))
        except Exception:
            if engine.state == "recovery_required":
                write("写入没有完成。请保持供电，不要退出 Fastboot，不要重启；运行“恢复已备份的分区”，它会给出写入之前的备份。 / "
                      "The write did not complete. Keep power, stay in Fastboot, do not reboot; run the restore entry, which offers the backup made before it.")
            raise

    try:
        engine.callback = progress
        write("第一步：强制完整备份 / Step 1: mandatory full backup")
        write("接好 RP2040-Zero；首次安装按住 BOOTSEL 插入 USB。 / Connect RP2040; hold BOOTSEL on first setup.")
        if destination is None:
            destination = read_path("备份保存位置（留空使用默认目录） / Backup destination (blank = default): ")
        status = engine.connect_backup(destination, enter=enter)
        require(status.get("write_enabled") is True and engine.state == "ready", "BACKUP_REQUIRED", "Full backup did not complete")
        write("全部分区备份已验证 / Full backup verified: " + str(engine.backup))
        if action == "backup":
            return status
        if action != "menu":
            perform(action)
            return engine.status()
        while engine.state == "ready":
            write("\n第二步：相机维护 / Step 2: maintenance\n"
                  "1  自签更新解锁 / Enable self-signed updates\n"
                  "2  查看或设置固件版本 / View or set version\n"
                  "3  分区恢复 / Restore partition\n"
                  "4  恢复官方验签 / Restore official verification\n"
                  "5  查看状态 / Inspect\n"
                  "6  退出 fastboot 并结束 / Reboot and exit\n"
                  "0  结束（保留 fastboot） / Exit (keep fastboot)")
            choice = read("> ").strip()
            if choice == "0":
                break
            try:
                if choice == "6":
                    show(engine.reboot())
                    break
                if choice == "5":
                    show(engine.inspect())
                elif choice in ("1", "2", "3", "4"):
                    perform({"1": "unlock", "2": "set_version", "3": "restore", "4": "restore_official"}[choice])
                else:
                    write("请输入 0–6 / Enter 0–6.")
            except ToolError as exc:
                if engine.state != "ready":
                    raise
                write(f"{exc.code}: {exc}\n{exc.hint}")
        return engine.status()
    except EOFError:
        raise ToolError("INPUT_CLOSED", "Maintenance input closed; no further action will be performed") from None
    finally:
        engine.callback = previous
        # Authorization cannot be reused by a caller after this workflow exits.
        engine.end_session()
