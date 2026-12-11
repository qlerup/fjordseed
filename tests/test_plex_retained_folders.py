from xml.etree import ElementTree as ET

import pytest

import download_storage as ds
from deploy.plex_retained_folders import reconcile


def test_new_and_existing_plex_library_modes_are_idempotent():
    root = ds.download_root()
    root.mkdir(exist_ok=True)
    sections = ET.Element('MediaContainer')
    def add(title, kind, paths):
        section = ET.SubElement(sections,'Directory',key=str(len(sections)+1),title=title,type=kind,
                                agent='agent',scanner='scanner',language='da-DK')
        for path in paths:
            ET.SubElement(section,'Location',path=str(path))
    add('Film','movie',[root/'Movie'])
    add('Serier','show',[root/'Series'])
    changes = []
    def request(path, method='GET', params=None):
        if method=='GET':
            return ET.tostring(sections)
        changes.append(method)
        if method=='POST':
            add(params['name'],params['type'],[params['location']])
        else:
            assert params['location']==[str(root/'Series'),str(root/'Drama')]
            ET.SubElement(sections[1],'Location',path=str(root/'Drama'))
    ds.create_retained_folder('Standup','new-movie')
    with pytest.raises(ValueError):
        ds.create_retained_folder('Drama','show')
    ds.create_retained_folder('Drama','new-show')
    mapping=ds.read(root/'.fjordseed-plex-folders.json',{})
    reconcile(root,mapping,request)
    reconcile(root,mapping,request)
    assert changes==['POST','POST']
    assert sections[3].get('title')=='Drama'
    assert sections[3].get('type')=='show'
    assert sections[3].find('Location').get('path')==str(root/'Drama')
    assert sections[2].get('title')=='Standup'
    assert sections[2].get('type')=='movie'
