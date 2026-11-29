"""Regression coverage for multi-disk capacity, excluding virtual/duplicate mounts."""
import types
import unittest
from unittest.mock import Mock, patch
from endnote.web import machine_agent as agent


class DiskCapacityTests(unittest.TestCase):
    def test_linux_real_mount_inventory_excludes_ram_snap_and_network(self):
        mountinfo = r'''1 0 259:3 / / rw - ext4 /dev/nvme0n1p3 rw
2 1 259:4 / /usr rw - ext4 /dev/nvme0n1p4 rw
3 1 259:4 /lib /bind rw - ext4 /dev/nvme0n1p4 rw
4 1 259:5 / /home rw - ext4 /dev/nvme0n1p5 rw
5 1 8:1 / /data rw - ext4 /dev/sda1 rw
6 1 8:2 / /media/data\040two rw - ext4 /dev/sdb1 rw
7 1 0:1 / /run rw - tmpfs tmpfs rw
8 1 7:0 / /snap/core/1 ro - squashfs /dev/loop0 ro
9 1 0:2 / /net rw - nfs server:/share rw
10 1 11:0 / /media/cd ro - iso9660 /dev/sr0 ro
'''
        with patch.object(agent.sys,'platform','linux'), patch.object(agent.Path,'read_text',return_value=mountinfo):
            self.assertEqual(agent.disk_mounts(),['/','/usr','/bind','/home','/data','/media/data two'])

    def test_system_home_and_four_tb_data_are_summed_without_bind_duplicates(self):
        mounts=['/','/usr','/bind','/home','/data']
        ids={'/':1,'/usr':2,'/bind':2,'/home':3,'/data':4}
        capacities={'/':(150,110),'/usr':(100,20),'/home':(250,190),'/data':(4000,3500)}
        def usage(path):
            total,used=capacities[path]
            return types.SimpleNamespace(total=total,used=used)
        with patch.object(agent,'disk_mounts',return_value=mounts), patch.object(agent.os,'stat',side_effect=lambda p:types.SimpleNamespace(st_dev=ids[p])), patch.object(agent.shutil,'disk_usage',side_effect=usage) as read:
            self.assertEqual(agent.disk_capacity(),(4500,3820))
            self.assertEqual(read.call_count,4)

    def test_unreadable_mount_does_not_hide_other_disks_or_become_zero(self):
        with patch.object(agent,'disk_mounts',return_value=['/broken','/data']), patch.object(agent.os,'stat',return_value=types.SimpleNamespace(st_dev=1)), patch.object(agent.shutil,'disk_usage',side_effect=[OSError('unmounted'),types.SimpleNamespace(total=4000,used=3500)]):
            self.assertEqual(agent.disk_capacity(),(4000,3500))
        with patch.object(agent,'disk_mounts',return_value=['/broken']), patch.object(agent.os,'stat',side_effect=OSError('unavailable')):
            self.assertEqual(agent.disk_capacity(),(None,None))

    def test_mount_table_unavailable_preserves_legacy_root_sample(self):
        with patch.object(agent.sys,'platform','linux'), patch.object(agent.Path,'read_text',side_effect=OSError('no proc')):
            self.assertEqual(agent.disk_mounts(),[agent.Path.home().anchor])

    def test_windows_fixed_drives_only(self):
        kernel=Mock()
        kernel.GetLogicalDrives.return_value=sum(1<<i for i in [2,3,4,25])
        kernel.GetDriveTypeW.side_effect=lambda p: {'C:':3,'D:':3,'E:':2,'Z:':4}[p.value[:2]]
        with patch.object(agent.sys,'platform','win32'),patch.object(agent.os,'name','nt'),patch.object(agent.ctypes,'windll',types.SimpleNamespace(kernel32=kernel),create=True):
            self.assertEqual([p[:2] for p in agent.disk_mounts()],['C:','D:'])

    def test_sample_uses_aggregate_capacity(self):
        with patch.object(agent.Collector,'cpu_times',return_value=None),patch.object(agent.Collector,'memory',return_value=(None,None)),patch.object(agent.Collector,'temperature',return_value=None),patch.object(agent,'gpu_metrics',return_value=[]),patch.object(agent,'disk_capacity',return_value=(4500,3820)):
            sample=agent.Collector().sample()
            self.assertEqual((sample['disk_total'],sample['disk_used']),(4500,3820))
