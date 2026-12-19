"""Offline smoke test: python dataset.py"""
from pathlib import Path
import hashlib
import numpy as np
import pandas as pd
from PIL import Image
import torch

class LungDataset(torch.utils.data.Dataset):
    def __init__(self,split="train",root=Path(__file__).parent):
        self.root=Path(root)
        self.rows=pd.read_csv(self.root/split/"manifest.csv",dtype={"sample_id":str})
        self.x=pd.read_parquet(self.root/"features.parquet").set_index('sample_id')
        self.x=self.x.loc[self.rows.sample_id].to_numpy(dtype=np.float32,copy=True)
    def __len__(self):return len(self.rows)
    def __getitem__(self,i):
        row=self.rows.iloc[i]
        images=[]
        for path in (row.image0,row.image1):
            with Image.open(self.root/path) as im:
                images.append(np.asarray(im,dtype=np.float32)/255.)
        text=(self.root/row.text).read_text(encoding='utf8')
        # Character hashing is only a smoke-test baseline.
        tokens=np.zeros(512,dtype=np.float32)
        for c in text:tokens[ord(c)%512]+=1
        tokens/=max(tokens.sum(),1)
        return torch.from_numpy(self.x[i]),torch.from_numpy(np.stack(images)),torch.from_numpy(tokens),int(row.label)

if __name__=="__main__":
    data=LungDataset()
    torch.manual_seed(42)
    x,img,txt,y=next(iter(torch.utils.data.DataLoader(data,batch_size=8)))
    inp=torch.cat((x,torch.nn.functional.adaptive_avg_pool2d(img,8).flatten(1),txt),dim=1)
    model=torch.nn.Linear(inp.shape[1],2)
    opt=torch.optim.Adam(model.parameters())
    loss=torch.nn.functional.cross_entropy(model(inp),y)
    assert torch.isfinite(loss)
    loss.backward();opt.step()
    print("batch",len(y),"features",x.shape,"images",img.shape,"text",txt.shape,"loss",loss.item())

