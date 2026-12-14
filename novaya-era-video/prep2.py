import cv2, numpy as np
S='brief/NovayaEra_video/screens/'; O='proj/assets/img/'
import shutil, glob, os
for f in glob.glob(S+'*.png'):
    shutil.copy(f, O+os.path.basename(f))
A='proj/assets/'
def cut(src,dst):
    a=cv2.imread(src); r=np.vstack([a[:1500],a[1705:]]); cv2.imwrite(dst,r); print(dst,r.shape)
cut(A+'01_full_clean.png',O+'01_full_cut.png')
cut(A+'09_full_clean.png',O+'09_full_cut.png')
cut(S+'07_otchety_rukovodstvo_full.png',O+'07_full_cut.png')
shutil.copy(A+'05_clean.png',O+'05_clean.png')
# tab bar overlays with alpha
def bar(src,dst):
    a=cv2.imread(src)[1490:1688]
    h,w=a.shape[:2]; m=np.zeros((h,w),np.uint8)
    def rr(x0,y0,x1,y1,r):
        cv2.rectangle(m,(x0+r,y0),(x1-r,y1),255,-1); cv2.rectangle(m,(x0,y0+r),(x1,y1-r),255,-1)
        for cx,cy in [(x0+r,y0+r),(x1-r,y0+r),(x0+r,y1-r),(x1-r,y1-r)]: cv2.circle(m,(cx,cy),r,255,-1)
    rr(18,1534-1490,762,1670-1490,46)
    rr(316,1502-1490,464,1650-1490,50)
    m[1662-1490:]=255
    m=cv2.GaussianBlur(m,(0,0),1.5)
    rgba=np.dstack([a,m]); cv2.imwrite(dst,rgba)
bar(S+'01_svodka.png',O+'bar_01.png')
bar(S+'07_otchety_rukovodstvo.png',O+'bar_07.png')
bar(S+'09_buhgalteriya.png',O+'bar_09.png')
# 19 without second bubble
a=cv2.imread(S+'19_chat_foto_otpravleno.png')
m=np.zeros(a.shape[:2],np.uint8); m[780:1285,160:775]=255
r=cv2.inpaint(a,m,15,cv2.INPAINT_TELEA)
bl=cv2.GaussianBlur(r,(0,0),12); mm=cv2.GaussianBlur(m.astype(np.float32)/255,(0,0),4)[...,None]
cv2.imwrite(O+'19_nobubble.png',(r*(1-mm)+bl*mm).astype(np.uint8))
b=a[788:1276,176:756]; cv2.imwrite(O+'19_bubble.png',b)
