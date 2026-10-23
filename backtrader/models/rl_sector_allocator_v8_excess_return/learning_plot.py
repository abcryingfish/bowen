"""导出各训练预算的验证/复核曲线，不以末期表现重新选择检查点。"""
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties
import numpy as np
import pandas as pd


def render(out):
    out=Path(out);frame=pd.read_csv(out/'summary.csv')
    font=FontProperties(fname='C:/Windows/Fonts/msyh.ttc')
    fig,axes=plt.subplots(2,3,figsize=(14,7),sharex=True)
    colors={'next_open':'#2473ab','close':'#d67422'}
    for i,period in enumerate(('validation_2023','2024_2026_continuous')):
        for mode,color in colors.items():
            group=frame[frame.period.eq(period)&frame['mode'].eq(mode)].sort_values('steps')
            for j,field in enumerate(('excess_total_return','max_drawdown','mean_exposure')):
                ax=axes[i,j];ax.plot(group.steps,group[field]*100,marker='o',label='次日开盘' if mode=='next_open' else '当日收盘',color=color)
                chosen=group[group.selected]
                ax.scatter(chosen.steps,chosen[field]*100,marker='*',s=180,color=color,edgecolors='black',linewidths=.5,zorder=4)
        for j,title in enumerate(('净超额收益 (百分点)','最大回撤 (%)','平均仓位 (%)')):
            ax=axes[i,j];ax.set_title(('2023 验证 · ' if i==0 else '2024–2026.08 复核 · ')+title,fontproperties=font)
            ax.set_xscale('log',base=2);ax.set_xticks([8192,32768,65536,131072],labels=['8,192','32,768','65,536','131,072'])
            ax.grid(alpha=.2);ax.spines[['top','right']].set_visible(False)
            if i==1:ax.set_xlabel('累计训练步数',fontproperties=font)
            if j==2:ax.axhline(70,ls='--',color='#ad3f42',alpha=.7)
            if j==1:ax.axhline(30,ls='--',color='#ad3f42',alpha=.7)
    axes[0,0].legend(prop=font,frameon=False)
    fig.suptitle('LSTM-PPO：固定历史反复学习，相对等权持有是否改善？',fontproperties=font,fontsize=16)
    fig.text(.5,.015,'星号为只按2023年选择的检查点；后期已查看、历史重构概率、单种子研究。',ha='center',fontproperties=font,fontsize=10)
    fig.tight_layout(rect=(0,.04,1,.94));fig.savefig(out/'learning_curve.png',dpi=160);fig.savefig(out/'learning_curve.pdf');plt.close(fig)


if __name__=='__main__':
    from .repeat_training import OUT
    render(OUT)
