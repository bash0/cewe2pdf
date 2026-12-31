# SPDX-License-Identifier:LGPL-3.0-only or GPL-3.0-only

# In this file it is permitted to catch exceptions on a broad basis since there
# are many things that can go wrong with file handling and parsing:
#    pylint: disable=bare-except,broad-except
# We're not quite at the level of documenting all the classes and functions yet :-)
#    pylint: disable=missing-function-docstring,missing-class-docstring,missing-module-docstring

# Copyright (c) 2020 by BarchSteel

from pathlib import Path
import os
import os.path
import logging
from dataclasses import dataclass
from lxml import etree
from PIL import Image

from clipart.areas import rasteriseClipart
from conversion.mcfNumbers import mcfFloat
from infrastructure.extraLoggers import configlogger

class Passepartout():
    def __init__(self):
        return

    @dataclass
    class decorationXmlInfo(): # pylint: disable=too-many-instance-attributes
        srcXmlFile: str
        designElementId: int
        decoration_id: str
        decoration_type: str
        designElementType: str
        maskFile: str
        clipartFile: str
        fotoarea_height: float
        fotoarea_width: float
        fotoarea_x: float
        fotoarea_y: float

    @staticmethod
    def extractInfoFromXml(xmlFileName: str, passepartoutid: int):
        for xmlInfo in Passepartout.extractAllInfosFromXml(xmlFileName):
            if xmlInfo.designElementId == passepartoutid:
                return xmlInfo
        return None

    @staticmethod
    def extractAllInfosFromXml(xmlFileName: str):
        """Yield the mask, optional artwork and photo opening for each recognised decoration.

        One resource file can describe several designs. The album refers to
        each design by its designElementId, which can occur at either XML level.
        """

        try:
            with open(xmlFileName, 'rb') as clipArtXml:
                xmlInfo = etree.parse(clipArtXml)
        except IOError as ioe:
            logging.error(f"I/O error({ioe.errno}): {ioe.strerror}")
            return None
        except Exception as e: # handle other exceptions such as attribute errors
            logging.error(f"Error: {e}")
            return None

        for decoration in xmlInfo.findall('decoration'):
            decoration_id = decoration.get('id')
            decoration_type = decoration.get('type')
            # Resource searches also encounter unrelated XML, such as saved
            # MCF areas whose ordinary <decoration/> has no resource type.
            if not decoration_type:
                continue
            # decoration_type is often "fading", so typeElement is then looking for <fading .../>
            typeElement = decoration.find(decoration_type)
            if typeElement is None:
                continue
            # assume these IDs are always integers.
            designElementId = decoration.get('designElementId')
            if designElementId is None:
                designElementId = typeElement.get('designElementId')
                if designElementId is None:
                    continue
            designElementId = int(designElementId)

            designElementType = typeElement.get('designElementType')
            maskFile = typeElement.get('file')
            clipartElement = typeElement.find('clipart')
            if clipartElement is not None:
                clipartFile = clipartElement.get('file')
            else:
                clipartFile = None
            fotoareaElement = typeElement.find('fotoarea')
            if fotoareaElement is not None:
                fotoarea_height = mcfFloat(fotoareaElement, 'height')
                fotoarea_width = mcfFloat(fotoareaElement, 'width')
                fotoarea_x = mcfFloat(fotoareaElement, 'x')
                fotoarea_y = mcfFloat(fotoareaElement, 'y')
            else:
                fotoarea_height = None
                fotoarea_width = None
                fotoarea_x = None
                fotoarea_y = None

            yield Passepartout.decorationXmlInfo(xmlFileName, designElementId, decoration_id, decoration_type,
                            designElementType, maskFile, clipartFile,
                            fotoarea_height, fotoarea_width, fotoarea_x, fotoarea_y)
        return None

    @staticmethod
    def buildElementIdIndex(directoryList: list[str] | tuple[str, ...] | str | Path | None) -> dict[int, str]:
        """Map each passepartout ID used by CEWE to the XML file describing its frame."""
        passepartoutIdDict: dict[int, str] = {}

        if directoryList is None:
            configlogger.error("No directories passed to Passepartout.buildElementIdIndex!")
            return passepartoutIdDict

        directories = (directoryList,) if isinstance(directoryList, (str, Path)) else directoryList

        configlogger.info("Refreshing decoration designElementId index.")

        # generate list of .xml files
        xmlFileList = []
        ext = ".xml"
        for path in directories:
            for dirpath, dirnames, filenames in os.walk(path): # dirnames pylint: disable=unused-variable
                for filename in (f for f in filenames if f.endswith(ext)):
                    xmlFileList.append(os.path.join(dirpath, filename))
                    # print(os.path.join(dirpath, filename))
        configlogger.info(f"Found {len(xmlFileList):d} XML files.")

        # Several IDs can point to one file. For repeated IDs the last file scanned wins.
        for curXmlFile in xmlFileList:
            # print("Parsing passepartout: {}".format(curXmlFile))
            for xmlInfo in Passepartout.extractAllInfosFromXml(curXmlFile):
                if xmlInfo is None:
                    continue  # this .xml file is not for a passepartout, or something went wrong
                if xmlInfo.designElementType == 'passepartout':
                    # print("Adding passepartout to dict: {}".format(curXmlFile))
                    passepartoutIdDict[xmlInfo.designElementId] = curXmlFile

        return passepartoutIdDict

    @staticmethod
    def getPassepartoutFileFullName(xmlInfo:decorationXmlInfo, fileName:str) -> str:
        if fileName is None:
            return None
        pathObj = Path(xmlInfo.srcXmlFile)
        # should not be needed: pathObj = pathObj.resolve()    # convert it to an absolute path
        basePath = pathObj.parent
        fullPath = basePath.joinpath(fileName)
        return str(fullPath)

    @staticmethod
    def getClipartFullName(xmlInfo:decorationXmlInfo) -> str:
        return Passepartout.getPassepartoutFileFullName(xmlInfo, xmlInfo.clipartFile)

    @staticmethod
    def getMaskFullName(xmlInfo:decorationXmlInfo) -> str:
        return Passepartout.getPassepartoutFileFullName(xmlInfo, xmlInfo.maskFile)

    @staticmethod
    def getFotoarea(xmlInfo, flipX=False, flipY=False):
        """Return the photo opening in the optionally mirrored frame's coordinates."""
        if xmlInfo.fotoarea_x is None:
            return 0, 0, 1, 1
        left, top = xmlInfo.fotoarea_x, xmlInfo.fotoarea_y
        width, height = xmlInfo.fotoarea_width, xmlInfo.fotoarea_height
        # Reflect the opening as well as the artwork. The photograph's pixels
        # keep their orientation, so reflecting the complete composite is wrong.
        if flipX:
            left = 1 - left - width
        if flipY:
            top = 1 - top - height
        return left, top, width, height

    # Keep dimensions, paint and mirror flags explicit, as in the clip-art rasteriser.
    @staticmethod
    def createShadowImage(photo, xmlInfo, areaWidth, areaHeight, alpha,  # pylint: disable=too-many-arguments
        colorReplacements, context, flipX=False, flipY=False):
        """Composite photo and frame alpha in the complete passepartout's coordinates."""
        frame = rasteriseClipart(Passepartout.getClipartFullName(xmlInfo),
            colorReplacements, areaWidth, areaHeight, alpha, context, flipX, flipY)
        if frame is None:
            return None
        with Image.open(frame.pngMemFile) as raster:
            frameImage = raster.convert('RGBA')

        # The frame canvas covers the whole area; the mask/photo canvas covers
        # only fotoarea. Paste without a mask: using the photo's alpha as a
        # paste mask would multiply it twice and weaken transparent shadows.
        left, top, width, height = Passepartout.getFotoarea(xmlInfo, flipX, flipY)
        left, top, width, height = (
            round(left * frameImage.width), round(top * frameImage.height),
            round(width * frameImage.width), round(height * frameImage.height))
        photo = photo.convert('RGBA').resize((width, height), context.image_resampling_filter)
        silhouette = Image.new('RGBA', frameImage.size, (0, 0, 0, 0))
        silhouette.paste(photo, (left, top))
        # Keep genuine holes in the artwork. Filling the outer bounding box
        # would wrongly cast a solid rectangular shadow through those gaps.
        return Image.alpha_composite(silhouette, frameImage)


if __name__ == '__main__':
    # only executed when this file is run directly.
    myDict = Passepartout.buildElementIdIndex(
        [r"C:\ProgramData\hps\1320",
         "C:/Program Files/dm/dm-Fotowelt/Resources/photofun/decorations"])
    testId = 125186
    testXmlInfo = Passepartout.extractInfoFromXml(myDict[testId], testId)
    print(testId)
    print(testXmlInfo)
    print(Passepartout.getClipartFullName(testXmlInfo))
