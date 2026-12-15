"""Match the actual media locations advertised by Plex before trying legacy links."""
from pathlib import PurePosixPath


def matching_sections(sections, target):
    path = PurePosixPath(target)
    matches = []
    for section in sections.findall('Directory'):
        if section.get('type') not in ('movie', 'show') or not section.get('key', '').isdigit():
            continue
        for location in section.findall('Location'):
            root = PurePosixPath(location.get('path', ''))
            if root.is_absolute() and root in path.parents:
                matches.append(section)
                break
    return matches
