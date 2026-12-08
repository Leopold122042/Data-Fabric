"""Install the platform's reviewed SkillHub packages into its control directory."""
import argparse
import os
from pathlib import Path
import tempfile
from urllib.parse import urlencode
from urllib.request import urlopen

from management.intake.skillhub import PACKAGES, VERSION, archive_path, coordinate, verified_archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control-dir', type=Path, default=os.environ.get(
        'MEDFABRIC_CONTROL_DIR', str(Path(__file__).resolve().parent / 'runtime')))
    parser.add_argument('--archives', type=Path, help='Install from previously downloaded <skill-id>.zip files')
    args = parser.parse_args()
    packages = {}
    for skill_id in PACKAGES:
        target = archive_path(args.control_dir, skill_id)
        if args.archives:
            data = (args.archives / f'{skill_id}.zip').read_bytes()
        elif target.is_file():
            data = target.read_bytes()
        else:
            query = urlencode({'slug': coordinate(skill_id), 'version': VERSION})
            with urlopen('https://api.skillhub.cn/api/v1/download?' + query, timeout=30) as response:
                data = response.read(2_000_000)
        with verified_archive(skill_id, data) as archive:
            archive.getinfo('SKILL.md')
        packages[skill_id] = data
    for skill_id, data in packages.items():
        target = archive_path(args.control_dir, skill_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(data)
                output.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        print(f'{coordinate(skill_id)} {VERSION}')


if __name__ == '__main__':
    main()
