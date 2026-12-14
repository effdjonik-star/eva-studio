import cv2, numpy as np
from PIL import Image
S='brief/NovayaEra_video/screens/'; O='proj/assets/'
def inpaint(src, boxes, dst):
    a=cv2.imread(S+src)
    m=np.zeros(a.shape[:2],np.uint8)
    for (x0,y0,x1,y1) in boxes: m[y0:y1,x0:x1]=255
    r=cv2.inpaint(a,m,9,cv2.INPAINT_TELEA)
    # smooth the filled area a bit
    bl=cv2.GaussianBlur(r,(0,0),6)
    mm=cv2.GaussianBlur(m.astype(np.float32)/255,(0,0),3)[...,None]
    r=(r*(1-mm)+bl*mm).astype(np.uint8)
    cv2.imwrite(O+dst,r)
inpaint('01_svodka_full.png',[(50,332,500,430)],'01_full_clean.png')
inpaint('05_zarplata.png',[(50,332,570,434)],'05_clean.png')
inpaint('09_buhgalteriya_full.png',[(50,494,570,594)],'09_full_clean.png')
