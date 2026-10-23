"""网页/脚本只运行已训练策略；不在HTTP线程中训练。"""
from datetime import datetime
import json
from pathlib import Path
import shutil


def run(*,codes,start_date,end_date,run_name='',frontend_buy_rules=None,frontend_sell_rules=None,
        frontend_buy_operator='and',frontend_sell_operator='or',progress=None,model_parameters=None):
    # 延迟导入torch/SB3，不拖慢现有模型注册列表。
    from .model import PolicyBundle,read
    from .training import ROOT
    from .evaluation import evaluate
    from .checks import validate_replay
    from .data import write_json,sha
    settings=read(Path(__file__).with_name('run_config.json'))
    if model_parameters is not None:
        if not isinstance(model_parameters,dict):raise ValueError('model_parameters必须是对象')
        unknown=set(model_parameters)-set(settings)
        if unknown:raise ValueError(f'未知RL配置: {sorted(unknown)}')
        parameters={**settings['parameters'],**model_parameters.get('parameters',{})}
        settings.update(model_parameters);settings['parameters']=parameters
    algorithm=settings['algorithm'];mode=settings['execution']
    if algorithm not in ('ppo','lstm_ppo') or mode not in ('close','next_open'):raise ValueError('RL算法/成交模式非法')
    if 'execution' in settings['parameters']:raise ValueError('成交模式仅在顶层execution配置')
    if not isinstance(settings['write_frontend'],bool):raise ValueError('write_frontend须为布尔值')
    seed=settings['seed']
    if seed is None:seed=read(ROOT/algorithm/'frozen_selection.json')[mode]['seed']
    if progress:progress("加载RL模型与数据",15,"核对模型哈希并读取冻结数据快照")
    bundle=PolicyBundle(settings['bundle'] or ROOT/algorithm/mode/f'seed_{seed}',{**settings['parameters'],'execution':mode})
    if bundle.metadata['algorithm']!=algorithm:raise ValueError('所选bundle算法与配置不一致')
    panel=bundle.load_panel(settings['dataset']);start,end=bundle.check_dates(panel,start_date,end_date)
    selected=[str(c).strip().upper() for c in codes]
    if len(selected)!=len(set(selected)) or set(selected)!=set(bundle.codes):
        raise ValueError('RL固定输入90个881板块，codes必须完整；不能静默删减或改变模型宇宙')
    if progress:progress('加载RL模型',20,f'{algorithm} / {mode}，完整90板块，逐日BT交互')
    run_tag=datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_RL'
    folder=Path('D:/database/sector_rl/replays')/run_tag;folder.mkdir(parents=True,exist_ok=False)
    for name in ('feature_schema.json','normalization.json','training_config.json','mlflow.json'):
        if (bundle.folder/name).exists():shutil.copy2(bundle.folder/name,folder/name)
    metrics=evaluate(panel,bundle.config,start,end,bundle,folder,progress=progress,accelerate_feed=True)
    if progress:progress('核验主策略账本',75,'核对订单、现金、份额及NAV')
    check=validate_replay(folder,panel,bundle.config)
    write_json(folder/'audit.json',check)
    if progress:progress('核验RL账本',75,'订单、现金、份额、NAV独立重建通过')
    benchmark_folder=folder/'hold_initial'
    benchmark=evaluate(panel,bundle.config,start,end,'hold_initial',benchmark_folder,progress=progress,phase='基准',accelerate_feed=True)
    if progress:progress('核验基准账本',94,'核对基准订单及资金闭合')
    validate_replay(benchmark_folder,panel,bundle.config)
    config=dict(adopt_model='rl_sector_allocator_v5',codes=bundle.codes,start_date=start,end_date=end,run_name=run_name,
        algorithm=algorithm,seed=bundle.metadata['seed'],bundle=str(bundle.folder),dataset=panel.path,
        model_sha256=bundle.complete['selected_sha256'],data_sha256=sha(Path(panel.path)/'panel.npz'),
        execution=bundle.config.to_dict(),config_changes=bundle.config_changes,
        frontend_rules_used=False,received_buy_rules=frontend_buy_rules,received_sell_rules=frontend_sell_rules,
        historical_reconstruction=True,evaluation_eligible=False,model_parameters=settings)
    summary={**metrics,'回测名称':run_name or f'881 RL {algorithm} {mode}',
        '回测开始日期':start,'回测结束日期':end,'回测结束日期是否包含':True,'初始资金':bundle.config.initial_cash,
        '策略最终总资产（扣手续费）':metrics['final_nav'],'最大回撤 (%)':100*metrics['max_drawdown'],
        '累计收益率（扣手续费）':100*metrics['total_return'],'年化收益率 (%)':100*metrics['annual_return'],
        '夏普比率':metrics['sharpe'],'索提诺比率':metrics['sortino'],'卡玛比率':metrics['calmar'],
        '总手续费':metrics['commission'],'滑点成本':metrics['slippage_cost'],'平均现金比例':100*(1-metrics['mean_exposure']),
        '年化换手率':100*metrics['annual_turnover'],'总交易次数':metrics['orders'],
        '买入持有最终资产':benchmark['final_nav'],'回测标的':bundle.codes,'回测配置':config,
        '研究提示':'历史重构概率；80%以上仓位为实盘约束；收益差须结合仓位差判断。'}
    if progress:progress('保存RL结果',96,'保存账本、汇总与前端收益曲线')
    write_json(folder/'config.json',config);write_json(folder/'summary.json',summary)
    saved=dict(summary=str(folder/'summary.json'),ledger=str(folder/'ledger.parquet'),
        orders=str(folder/'orders.parquet'),positions=str(folder/'positions.parquet'),actions=str(folder/'actions.parquet'))
    curve_info={}
    if settings['write_frontend']:
        from .frontend_export import export
        frontend,curve_info=export(folder,panel,bundle.config,run_tag,summary,benchmark_folder);saved.update(frontend)
    result=dict(run_tag=run_tag,summary=summary,saved_paths=saved,curve_info=curve_info,config=config)
    write_json(folder/'result.json',result)
    if progress:progress('保存RL结果',100,'回放和独立账本自检完成')
    return result


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--start',required=True);parser.add_argument('--end',required=True)
    parser.add_argument('--config',type=Path,default=Path(__file__).with_name('run_config.json'));parser.add_argument('--name',default='')
    args=parser.parse_args();settings=json.loads(args.config.read_text(encoding='utf-8'))
    schema=json.loads((Path(settings['dataset'])/'feature_schema.json').read_text(encoding='utf-8'))
    result=run(codes=schema['codes'],start_date=args.start,end_date=args.end,run_name=args.name,model_parameters=settings)
    print(json.dumps(dict(run_tag=result['run_tag'],saved_paths=result['saved_paths']),ensure_ascii=False))
