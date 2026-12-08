"""Pinned SkillHub packages and the platform workflows they enable."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO

from platform_core.storage import DomainError


VERSION = '1.0.0'
PACKAGES = {
    'shuju-viz': ('user_e37a906a', '72566fe2a094d361c4d6dcdea39ea2e098a6bde610296dff1daeff269fa4b669'),
    'generate-report123': ('user_af28adda', 'e0d1860b30fd964033ea72060c6eecef245bfb24a5f12fbaed78ccc465c670c7'),
    'data-visualization': ('user_01168fee', '1ce6c164bfaed73d03ac55b58f61b4f5ae8a89ad567046f9b7a133b4db1b0080'),
    'excel-data-cleaner-hpy': ('user_e5d8216f', '46312c082299a6706999828648ca139b3d06192707c7ad0cd04f6ea13b0e4bbd'),
}
HTML_SKILLS = frozenset(PACKAGES) - {'excel-data-cleaner-hpy'}


def coordinate(skill_id):
    return f'@{PACKAGES[skill_id][0]}/{skill_id}'


def archive_path(control_root, skill_id):
    return Path(control_root) / 'skillhub' / f'{skill_id}-{VERSION}.zip'


def verified_archive(skill_id, data):
    if sha256(data).hexdigest() != PACKAGES[skill_id][1]:
        raise DomainError('SkillHub 安装包未通过版本校验，请重新安装指定版本。', 503)
    return ZipFile(BytesIO(data))


def read_member(control_root, skill_id, name):
    try:
        data = archive_path(control_root, skill_id).read_bytes()
    except FileNotFoundError:
        raise DomainError('此 SkillHub 安装包未安装，请联系平台管理员。', 503) from None
    with verified_archive(skill_id, data) as archive:
        return archive.read(name).decode('utf-8')
