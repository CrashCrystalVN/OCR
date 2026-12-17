"""Exercise the actual firmware loop with simulated GPIO and time, no serial device."""
import argparse
from pathlib import Path
import struct
import subprocess
import tempfile

from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV32
from unicorn.riscv_const import UC_RISCV_REG_A0, UC_RISCV_REG_PC, UC_RISCV_REG_SP


def emulate(path):
    elf = path.read_bytes()
    entry, offset = struct.unpack_from("<II", elf, 24)
    step, count = struct.unpack_from("<HH", elf, 42)
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
    memory_size = 8 * 1024 * 1024
    cpu.mem_map(0, memory_size)
    for i in range(count):
        kind, start, addr, _, length = struct.unpack_from("<5I", elf, offset + step*i)
        if kind == 1 and length:
            cpu.mem_write(addr, elf[start:start+length])
    cpu.reg_write(UC_RISCV_REG_SP, memory_size - 16)
    cpu.emu_start(entry, 0, timeout=30000000)
    if cpu.reg_read(UC_RISCV_REG_PC):
        raise TimeoutError("probe did not return")
    return cpu.reg_read(UC_RISCV_REG_A0)


def main():
    base = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", default="riscv32-esp-elf-g++")
    parser.add_argument("--firmware", type=Path, default=base.parents[1]/"esp32_firmware")
    args = parser.parse_args()
    template = (base/"probe.cpp.in").read_text(encoding="utf8")
    flags = ["-I"+str(base), "-I"+str(args.firmware.resolve()), "-march=rv32im", "-mabi=ilp32",
             "-Os", "-ffreestanding", "-nostdlib", "-fno-exceptions", "-fno-rtti", "-fno-builtin",
             "-fno-stack-protector", "-msmall-data-limit=0", "-Wl,-e,probe,--no-relax,-Ttext=0x10000"]
    failures = []
    with tempfile.TemporaryDirectory() as folder:
        for name, code in cases:
            Path(folder, "run.cpp").write_text(template.replace("/*CASE*/", code), encoding="utf8")
            subprocess.run([args.compiler, *flags, "run.cpp", "-o", "run.elf"], cwd=folder, check=True)
            result = emulate(Path(folder, "run.elf"))
            print(name, result, flush=True)
            if result:
                failures.append(name)
    if failures:
        raise SystemExit("Failed: " + ", ".join(failures))



def cmd(s):
 v=0
 for c in s:v^=ord(c)
 return f'handleCommand("{s}*{v:02X}");'
def pulse(pin):
 return f'pins[{pin}]=HIGH;loop();fakeMs+=40;loop();pins[{pin}]=LOW;loop();fakeMs+=40;loop();'
def wait(ms):
 return f'fakeMs+={ms};loop();'
on=cmd('CONV_ON')
book=on+pulse(18)+wait(650)+pulse(17)+wait(750)
gone=book+pulse(15)+wait(120)
cases=[]
for command in ['1R','2R','PASS']:
 route=cmd(command+'@late')
 cases.append(('past_end_'+command, gone+route+route+"""
 if(station1Queue.count || station2Queue.count)return 10;
 if(aiPendingCount || s1UnmatchedPasses)return 11;
 if(!event("OP_FAIL:late") || event("OP_DONE:late"))return 12;
 if(!event("ACK: DUP"))return 13;
 return 0;"""))
 cases.append(('between_'+command,book+route+('return station2Queue.count!=1 || station1Queue.count || aiPendingCount;' if command!='1R' else 'return station1Queue.count || !event("OP_FAIL:late");')))
 cases.append(('normal_'+command,on+pulse(18)+route+'return station1Queue.count!=1 || station2Queue.count || aiPendingCount;'))
cases.append(('two_books',gone+wait(800)+pulse(18)+wait(550)+pulse(17)+cmd('2R@first')+cmd('2R@second')+"""
 if(!event("OP_FAIL:first") || station2Queue.count!=1 || aiPendingCount)return 14;
 if(!(station2Queue.ops[station2Queue.head]=="second"))return 15;
 return 0;"""))
cases.append(('cancel',gone+cmd('CANCEL')+wait(800)+pulse(18)+cmd('PASS@fresh')+'return station1Queue.count!=1 || station2Queue.count || aiPendingCount;'))
cases.append(('stray',on+pulse(15)+wait(800)+pulse(18)+cmd('2R@fresh')+'return station1Queue.count!=1 || station2Queue.count || aiPendingCount;'))
cases.append(('delayed',gone+cmd('STATUS')+wait(3800)+cmd('STATUS')+wait(2500)+cmd('2R@late')+'return (station1Queue.count || station2Queue.count || !event("OP_FAIL:late")) ? 16 : 0;'))
pair=on+pulse(18)+wait(500)+pulse(18)+wait(500)+pulse(17)+wait(550)+pulse(17)+wait(350)+pulse(15)+wait(320)+pulse(15)
cases.append(('two_gone',pair+cmd('2R@a')+cmd('PASS@b')+'return !event("OP_FAIL:a") || !event("OP_FAIL:b") || station2Queue.count || station1Queue.count;'))
cases.append(('manual',gone+cmd('M1R')+cmd('2R@late')+'return !event("OP_FAIL:late") || station1Queue.count!=1 || station2Queue.count;'))
cases.append(('reset',gone+cmd('RESET')+on+wait(800)+pulse(18)+cmd('2R@fresh')+'return station1Queue.count!=1 || station2Queue.count;'))
cases.append(('timeout',gone+cmd('STATUS')+(wait(4000)+cmd('STATUS'))*3+pulse(18)+cmd('2R@fresh')+'return station1Queue.count!=1 || station2Queue.count;'))
cases.append(('bounce',book+pulse(15)+pulse(15)+cmd('2R@late')+wait(900)+pulse(18)+cmd('2R@fresh')+'return !event("OP_FAIL:late") || station1Queue.count!=1 || station2Queue.count;'))

if __name__ == "__main__":
    main()
